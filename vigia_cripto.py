import os
import time
import json
import requests
import csv
import shutil
import logging
from datetime import datetime, timedelta, date
from dotenv import load_dotenv
import yfinance as yf
import pandas as pd
import pandas_ta as ta
from openai import OpenAI
from pionex_python import Orders, Account

logging.getLogger('yfinance').setLevel(logging.CRITICAL)

# --- 1. CONFIGURACIÓN INICIAL ---
load_dotenv()
deepseek_key = os.getenv("DEEPSEEK_API_KEY")
pionex_key = os.getenv("PIONEX_API_KEY")
pionex_secret = os.getenv("PIONEX_SECRET_KEY")

orders_client = Orders(pionex_key, pionex_secret)
account_client = Account(pionex_key, pionex_secret)
client = OpenAI(api_key=deepseek_key, base_url="https://api.deepseek.com")

# --- CONFIGURACIÓN DEL RADAR ---
EXCLUIR_BASES = ['USDT', 'USDC', 'BUSD', 'TUSD', 'DAI', 'FDUSD']
VOLUMEN_MINIMO_24H = 200000  
TOP_N_POR_VOLATILIDAD = 30  
MAX_PUMP_24H_PCT = 0.15 

# --- PARÁMETROS DE ESTRATEGIA ---
TRAILING_STOP_PCT = 0.03   
TIEMPO_VIGIA = 1800        
TIEMPO_ANALISIS = 14400    
PORCENTAJE_RIESGO_POR_OPERACION = 0.02  
MINIMO_USDT_POR_COMPRA = 3.0 
MAX_DRAWDOWN_DIARIO = 0.05 
TIEMPO_COOLDOWN_HORAS = 4

# --- ARCHIVOS DE ESTADO (En carpeta 'datos' para sincronizar) ---
CARPETA_DATOS = "datos"
if not os.path.exists(CARPETA_DATOS):
    os.makedirs(CARPETA_DATOS)

ARCHIVO_POSICIONES = os.path.join(CARPETA_DATOS, "posiciones_pionex.json")
ARCHIVO_COOLDOWNS = os.path.join(CARPETA_DATOS, "cooldowns_pionex.json")
ARCHIVO_ESTADO_DIARIO = os.path.join(CARPETA_DATOS, "estado_diario_pionex.json")
ARCHIVO_PAUSA = os.path.join(CARPETA_DATOS, "pausa_pionex.txt")
ARCHIVO_REGLAS_ORO = os.path.join(CARPETA_DATOS, "reglas_de_oro_pionex.txt")
ARCHIVO_ULTIMO_ANALISIS = os.path.join(CARPETA_DATOS, "ultimo_analisis_pionex.json")
ARCHIVO_DIARIO = os.path.join(CARPETA_DATOS, "diario_trading_pionex.txt")
ARCHIVO_OPERACIONES = os.path.join(CARPETA_DATOS, "operaciones_pionex.csv")
ARCHIVO_HISTORICO_CARTERA = os.path.join(CARPETA_DATOS, "historico_cartera.csv")

# --- 2. GESTIÓN DE ESTADO Y MEMORIA ---
def cargar_json(archivo):
    if os.path.exists(archivo):
        try:
            with open(archivo, "r") as f: return json.load(f)
        except: return {}
    return {}

def guardar_json(archivo, datos):
    with open(archivo, "w") as f: json.dump(datos, f, indent=4)

def crear_reglas_de_oro():
    print("🧠 Destilando sabiduría: Generando nuevas Reglas de Oro...")
    diario_viejo = ""
    if os.path.exists(ARCHIVO_DIARIO):
        with open(ARCHIVO_DIARIO, "r", encoding="utf-8") as f: diario_viejo = f.read()
    reglas_anteriores = ""
    if os.path.exists(ARCHIVO_REGLAS_ORO):
        with open(ARCHIVO_REGLAS_ORO, "r", encoding="utf-8") as f: reglas_anteriores = f.read()

    prompt = f"""
    Eres un gestor de fondos de inversión veterano. Fusiona las REGLAS ANTERIORES y el DIARIO NUEVO para crear un Manual de Sabiduría actualizado.
    REGLAS ANTERIORES: {reglas_anteriores}
    DIARIO NUEVO: {diario_viejo[:20000]} 
    Devuelve EXCLUSIVAMENTE el nuevo listado de reglas actualizado, sin introducciones.
    """
    try:
        response = client.chat.completions.create(model="deepseek-chat", messages=[{"role": "user", "content": prompt}], temperature=0.3)
        with open(ARCHIVO_REGLAS_ORO, "w", encoding="utf-8") as f:
            f.write("=== MANUAL DE SABIDURÍA (PIONEX) ===\n" + response.choices[0].message.content.strip() + "\n\n")
        print("✅ Manual de Sabiduría actualizado.")
    except Exception as e: print(f"❌ Error creando Reglas de Oro: {e}")

def mantenimiento_diario():
    print("🧹 Ejecutando mantenimiento de archivos...")
    fecha_actual = datetime.now().strftime("%Y%m%d")
    if os.path.exists(ARCHIVO_DIARIO) and os.path.getsize(ARCHIVO_DIARIO) > 1024 * 1024:
        crear_reglas_de_oro()
        os.rename(ARCHIVO_DIARIO, os.path.join(CARPETA_DATOS, f"diario_backup_{fecha_actual}.txt"))
    if os.path.exists(ARCHIVO_OPERACIONES) and os.path.getsize(ARCHIVO_OPERACIONES) > 2 * 1024 * 1024:
        os.rename(ARCHIVO_OPERACIONES, os.path.join(CARPETA_DATOS, f"operaciones_backup_{fecha_actual}.csv"))
    for root, dirs, files in os.walk("."):
        for d in dirs:
            if d == "__pycache__": shutil.rmtree(os.path.join(root, d))

posiciones_abiertas = cargar_json(ARCHIVO_POSICIONES)
cooldowns = cargar_json(ARCHIVO_COOLDOWNS)
estado_diario = cargar_json(ARCHIVO_ESTADO_DIARIO)
ultimo_analisis = cargar_json(ARCHIVO_ULTIMO_ANALISIS)

hoy = str(date.today())
if estado_diario.get("fecha") != hoy:
    try:
        balances_dict = account_client.get_balance_dict()
        saldo_usdt = float(balances_dict.get('USDT', {}).get('free', 0.0))
        estado_diario = {"fecha": hoy, "valor_inicial": saldo_usdt}
        guardar_json(ARCHIVO_ESTADO_DIARIO, estado_diario)
        mantenimiento_diario()
    except Exception as e:
        estado_diario = {"fecha": hoy, "valor_inicial": 90.0}
VALOR_INICIAL_DIA = estado_diario["valor_inicial"]

def registrar_csv(ticker, accion, precio, resultado_pct=0):
    archivo_existe = os.path.isfile(ARCHIVO_OPERACIONES)
    with open(ARCHIVO_OPERACIONES, "a", newline="") as f:
        writer = csv.writer(f)
        if not archivo_existe: writer.writerow(["Fecha", "Ticker", "Accion", "Precio", "Resultado_%"])
        writer.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ticker, accion, f"{precio:.6f}", f"{resultado_pct:.2f}%"])

def registrar_historico_cartera():
    try:
        balances_dict = account_client.get_balance_dict()
        saldo_usdt = float(balances_dict.get('USDT', {}).get('free', 0.0))
        valor_total = saldo_usdt
        
        for ticker, datos in posiciones_abiertas.items():
            try:
                df = yf.download(ticker, period="1d", interval="4h", progress=False)
                if not df.empty:
                    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
                    precio_actual = float(df['Close'].iloc[-1])
                    qty = datos.get('qty', 0.0)
                    if qty == 0: qty = 3.0 / datos['precio_entrada']
                    valor_total += precio_actual * qty
            except: pass
            
        archivo_existe = os.path.isfile(ARCHIVO_HISTORICO_CARTERA)
        with open(ARCHIVO_HISTORICO_CARTERA, "a", newline="") as f:
            writer = csv.writer(f)
            if not archivo_existe: writer.writerow(["Fecha", "Valor_Total"])
            writer.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), f"{valor_total:.2f}"])
    except Exception as e: pass

def leer_memoria():
    memoria = ""
    if os.path.exists(ARCHIVO_REGLAS_ORO):
        with open(ARCHIVO_REGLAS_ORO, "r", encoding="utf-8") as f: memoria += f.read() + "\n"
    if os.path.exists(ARCHIVO_DIARIO):
        with open(ARCHIVO_DIARIO, "r", encoding="utf-8") as f: memoria += "ÚLTIMAS LECCIONES:\n" + f.read()
    return memoria if memoria else "No hay errores pasados registrados."

def guardar_memoria(leccion):
    with open(ARCHIVO_DIARIO, "a", encoding="utf-8") as file: file.write(f"--- Registro ---\nLección: {leccion}\n\n")

# --- 3. EL RADAR ---
def obtener_radar_oportunidades():
    print("🛰️  Escaneando TODO el mercado de Pionex...")
    try:
        url_symbols = "https://api.pionex.com/api/v1/common/symbols"
        resp_sym = requests.get(url_symbols, timeout=10).json()
        all_symbols = resp_sym.get('data', {}).get('symbols', [])
        
        pares_validos = []
        min_amounts = {}
        for s in all_symbols:
            if s.get('type') == 'SPOT' and s['symbol'].endswith('_USDT'):
                base_coin = s['symbol'].split('_')[0]
                if base_coin not in EXCLUIR_BASES:
                    pares_validos.append(s['symbol'])
                    min_amounts[s['symbol']] = float(s.get('minAmount', 2.0))

        url_tickers = "https://api.pionex.com/api/v1/market/tickers"
        resp_tick = requests.get(url_tickers, timeout=10).json()
        all_tickers = resp_tick.get('data', {}).get('tickers', [])
        
        oportunidades = []
        for t in all_tickers:
            if t['symbol'] in pares_validos:
                try:
                    vol = float(t.get('volume', 0))
                    p_open = float(t.get('open', 0))
                    p_max = float(t.get('high', 0))
                    p_min = float(t.get('low', 0))
                    if p_open > 0 and vol > VOLUMEN_MINIMO_24H:
                        pump_pct = (p_max - p_open) / p_open
                        if pump_pct > MAX_PUMP_24H_PCT: continue
                        volatilidad = (p_max - p_min) / p_open
                        oportunidades.append({'symbol': t['symbol'], 'volatilidad': volatilidad})
                except: pass
        
        oportunidades.sort(key=lambda x: x['volatilidad'], reverse=True)
        top_nombres = [o['symbol'] for o in oportunidades[:TOP_N_POR_VOLATILIDAD]]
        
        mapeo_final = {}
        for sym_pionex in top_nombres:
            base = sym_pionex.split('_')[0]
            mapeo_final[f"{base}-USD"] = sym_pionex
        
        print(f"🎯 Radar actualizado. {len(mapeo_final)} oportunidades sólidas.")
        return mapeo_final, min_amounts
    except Exception as e:
        print(f"⚠️ Error en radar: {e}. Usando lista de respaldo.")
        return {"BTC-USD": "BTC_USDT", "ETH-USD": "ETH_USDT", "SOL-USD": "SOL_USDT"}, {}

# --- 4. ANÁLISIS ---
def obtener_miedo_codicia():
    try:
        response = requests.get("https://api.alternative.me/fng/", timeout=10)
        data = response.json()
        return f"Miedo/Codicia: {data['data'][0]['value']} ({data['data'][0]['value_classification']})"
    except: return "Miedo/Codicia: No disponible"

def obtener_noticias_y_sentimiento(ticker_yahoo):
    base = ticker_yahoo.split('-')[0]
    try:
        url = f"https://min-api.cryptocompare.com/data/v2/news/?categories={base}&limit=5"
        response = requests.get(url, timeout=10)
        data = response.json()
        if data.get('Data'):
            titulares = []
            puntuacion = 0
            for art in data['Data'][:5]:
                titulares.append(f"- {art['title']}")
                sentimiento = art.get('sentiment', 'NEUTRAL').upper()
                if sentimiento == 'POSITIVE': puntuacion += 1
                elif sentimiento == 'NEGATIVE': puntuacion -= 1
            score = puntuacion / 5.0  
            return "\n".join(titulares), score
        return "Sin noticias recientes.", 0.0
    except: return "Error cargando noticias.", 0.0

def obtener_datos_y_analisis(ticker_yahoo):
    try:
        df = yf.download(ticker_yahoo, period="1y", interval="4h", progress=False)
        if df.empty: return None, None
        if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
        
        df.ta.sma(length=20, append=True)
        df.ta.sma(length=50, append=True)
        df.ta.rsi(length=14, append=True)
        df.ta.macd(fast=12, slow=26, signal=9, append=True)
        df.ta.obv(append=True)
        
        df['SMA_BOLL'] = df['Close'].rolling(window=20).mean()
        df['STD_BOLL'] = df['Close'].rolling(window=20).std()
        df['BOLL_UPPER'] = df['SMA_BOLL'] + (df['STD_BOLL'] * 2)
        df['BOLL_LOWER'] = df['SMA_BOLL'] - (df['STD_BOLL'] * 2)
        
        ultimo_precio = float(df['Close'].iloc[-1])
        sma20 = float(df['SMA_20'].iloc[-1])
        sma50 = float(df['SMA_50'].iloc[-1])
        rsi = float(df['RSI_14'].iloc[-1])
        macd = float(df['MACD_12_26_9'].iloc[-1])
        macd_signal = float(df['MACDs_12_26_9'].iloc[-1])
        boll_lower = float(df['BOLL_LOWER'].iloc[-1])
        boll_upper = float(df['BOLL_UPPER'].iloc[-1])
        
        noticias, score_noticias = obtener_noticias_y_sentimiento(ticker_yahoo)
        fear_greed = obtener_miedo_codicia()

        resumen = f"""
        Análisis de {ticker_yahoo} (4h):
        - Precio: ${ultimo_precio:.6f} | SMA20: ${sma20:.6f} | SMA50: ${sma50:.6f}
        - Tendencia: {'Alcista' if sma20 > sma50 else 'Bajista'}
        - RSI: {rsi:.2f} | MACD: {'Positivo' if macd > macd_signal else 'Negativo'}
        - Bollinger: Inferior ${boll_lower:.6f} | Superior ${boll_upper:.6f}
        - {fear_greed}
        - SCORE SENTIMIENTO: {score_noticias:.2f}
        Noticias: {noticias}
        """
        return ultimo_precio, resumen
    except Exception:
        return None, None

# --- 5. INTELIGENCIA ARTIFICIAL ---
def analizar_entrada(ticker_yahoo, resumen_tecnico):
    if ticker_yahoo in posiciones_abiertas: return "MANTENER"
    if ticker_yahoo in cooldowns:
        tiempo_restante = (datetime.fromisoformat(cooldowns[ticker_yahoo]) - datetime.now()).total_seconds()
        if tiempo_restante > 0:
            print(f"🧊 {ticker_yahoo} en Cooldown. Faltan {tiempo_restante/60:.0f} mins.")
            return "MANTENER"

    print(f"🤔 Analizando entrada para {ticker_yahoo} (4h)...")
    memoria = leer_memoria()
    
    prompt = f"""
    Eres un trader cuantitativo experto. Prioriza el PRECIO y los INDICADORES TÉCNICOS.
    Analizas {ticker_yahoo} en velas de 4 HORAS.
    DATOS: {resumen_tecnico}
    LECCIONES PASADAS: {memoria}
    REGLAS:
    1. RSI < 35 o toca banda inferior Bollinger -> COMPRAR.
    2. MACD cruza a positivo -> COMPRAR.
    3. RSI > 70 -> MANTENER.
    4. Noticias catastroficas (Score < -0.8) y tecnica no clara -> MANTENER.
    Responde EXCLUSIVAMENTE: COMPRAR o MANTENER.
    """
    try:
        response = client.chat.completions.create(model="deepseek-chat", messages=[{"role": "user", "content": prompt}], temperature=0.0)
        return response.choices[0].message.content.strip().upper()
    except: return "MANTENER"

def generar_reflexion(ticker_yahoo, precio_entrada, precio_venta, motivo):
    beneficio_pct = ((precio_venta - precio_entrada) / precio_entrada) * 100
    prompt = f"Cierra {ticker_yahoo}. Entrada: ${precio_entrada:.6f}, Salida: ${precio_venta:.6f}. Resultado: {beneficio_pct:.2f}%. Motivo: {motivo}. Escribe una lección de 2 líneas."
    try:
        response = client.chat.completions.create(model="deepseek-chat", messages=[{"role": "user", "content": prompt}], temperature=0.7)
        guardar_memoria(response.choices[0].message.content.strip())
    except: pass
    registrar_csv(ticker_yahoo, "VENTA", precio_venta, beneficio_pct)
    if beneficio_pct < 0:
        cooldowns[ticker_yahoo] = (datetime.now() + timedelta(hours=TIEMPO_COOLDOWN_HORAS)).isoformat()
        guardar_json(ARCHIVO_COOLDOWNS, cooldowns)

# --- 6. EJECUCIÓN ---
def sincronizar_con_pionex():
    print("🔄 Sincronizando memoria con Pionex...")
    try:
        held_coins = account_client.get_held_coins()
        print(f"🔍 Monedas detectadas por Pionex: {held_coins}")
        balances_dict = account_client.get_balance_dict()
        tickers_en_pionex = set()
        for coin in held_coins:
            if coin != 'USDT':
                ticker_yahoo = f"{coin}-USD"
                free_amount = float(balances_dict.get(coin, {}).get('free', 0.0))
                if free_amount > 0.0:
                    tickers_en_pionex.add(ticker_yahoo)
        for ticker in tickers_en_pionex:
            if ticker not in posiciones_abiertas:
                print(f"⚠️ Posición huérfana: {ticker}. Añadiendo.")
                precio_actual, _ = obtener_datos_y_analisis(ticker)
                posiciones_abiertas[ticker] = {
                    "precio_entrada": precio_actual if precio_actual else 0.0,
                    "precio_maximo": precio_actual if precio_actual else 0.0,
                    "qty": 0.0 
                }
        tickers_fantasma = list(posiciones_abiertas.keys())
        for ticker in tickers_fantasma:
            if ticker not in tickers_en_pionex:
                print(f"🧹 Posición fantasma {ticker} eliminada.")
                del posiciones_abiertas[ticker]
        guardar_json(ARCHIVO_POSICIONES, posiciones_abiertas)
    except Exception as e: print(f"❌ No se pudo sincronizar: {e}")

def ejecutar_compra(ticker_yahoo, precio_actual, cantidad_a_invertir, min_amount_usdt, ticker_pionex):
    try:
        if cantidad_a_invertir < min_amount_usdt:
            print(f"⏭️ Omitiendo {ticker_yahoo}: Queremos invertir {cantidad_a_invertir:.2f} USDT, pero el mínimo es {min_amount_usdt:.2f} USDT.")
            return
        print(f"🤖 Comprando {cantidad_a_invertir:.2f} USDT de {ticker_pionex}...")
        order = orders_client.market_buy(ticker_pionex, amount=cantidad_a_invertir)
        print(f"✅ Compra ejecutada. ID: {order.get('data', {}).get('orderId')}")
        qty_comprada = cantidad_a_invertir / precio_actual
        posiciones_abiertas[ticker_yahoo] = {"precio_entrada": precio_actual, "precio_maximo": precio_actual, "qty": qty_comprada}
        guardar_json(ARCHIVO_POSICIONES, posiciones_abiertas)
        registrar_csv(ticker_yahoo, "COMPRA", precio_actual)
    except Exception as e: print(f"❌ Error al comprar: {e}")

def ejecutar_venta(ticker_yahoo, qty, motivo, ticker_pionex):
    print(f"🚨 {motivo} para {ticker_yahoo}. Vendiendo...")
    try:
        coin = ticker_pionex.split('_')[0]
        balances_dict = account_client.get_balance_dict()
        cantidad_a_vender = float(balances_dict.get(coin, {}).get('free', 0.0))
        if cantidad_a_vender <= 0:
            print(f"⚠️ No hay saldo de {coin} para vender.")
            return
        df = yf.download(ticker_yahoo, period="1d", interval="4h", progress=False)
        if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
        precio_venta = float(df['Close'].iloc[-1])
        precio_entrada = posiciones_abiertas[ticker_yahoo]["precio_entrada"]
        order = orders_client.market_sell(ticker_pionex, size=cantidad_a_vender)
        print(f"✅ Venta ejecutada. ID: {order.get('data', {}).get('orderId')}")
        del posiciones_abiertas[ticker_yahoo]
        guardar_json(ARCHIVO_POSICIONES, posiciones_abiertas)
        generar_reflexion(ticker_yahoo, precio_entrada, precio_venta, motivo)
    except Exception as e: print(f"❌ Error al vender: {e}")

# --- 7. BUCLE PRINCIPAL ---
if __name__ == "__main__":
    print("🚀 INICIANDO VIGÍA CRIPTO...")
    sincronizar_con_pionex()
    while True:
        if os.path.exists(ARCHIVO_PAUSA):
            print(f"⏸️ Bot PAUSADO. Esperando 60 segundos...")
            time.sleep(60)
            continue 
        hora_inicio = datetime.now().strftime("%H:%M:%S")
        print(f"\n⏰ [INICIO DEL CICLO] {hora_inicio}")
        radar_actual, min_amounts = obtener_radar_oportunidades()
        try:
            balances_dict = account_client.get_balance_dict()
            saldo_usdt = float(balances_dict.get('USDT', {}).get('free', 0.0))
            drawdown = (VALOR_INICIAL_DIA - saldo_usdt) / VALOR_INICIAL_DIA
            if drawdown >= MAX_DRAWDOWN_DIARIO:
                print("🚨 DRAWDOWN ALCANZADO. VENDIENDO TODO...")
                for t in list(posiciones_abiertas.keys()):
                    tp = radar_actual.get(t, t.replace("-", "_"))
                    ejecutar_venta(t, 0, "BOTÓN DE PÁNICO", tp)
                exit()
        except: pass
        registrar_historico_cartera()
        todas_las_monedas = set(radar_actual.keys()) | set(posiciones_abiertas.keys())
        for ticker_yahoo in todas_las_monedas:
            ticker_pionex = radar_actual.get(ticker_yahoo, ticker_yahoo.replace("-", "_"))
            min_compra_esta_moneda = min_amounts.get(ticker_pionex, 2.0)
            precio_actual, resumen_tecnico = obtener_datos_y_analisis(ticker_yahoo)
            if precio_actual is None: 
                time.sleep(1)
                continue
            if ticker_yahoo in posiciones_abiertas:
                pos = posiciones_abiertas[ticker_yahoo]
                if precio_actual > pos["precio_maximo"]:
                    pos["precio_maximo"] = precio_actual
                    guardar_json(ARCHIVO_POSICIONES, posiciones_abiertas)
                stop_level = pos["precio_maximo"] * (1 - TRAILING_STOP_PCT)
                print(f"👀 {ticker_yahoo} | Px: ${precio_actual:.6f} | Max: ${pos['precio_maximo']:.6f} | Stop (3%): ${stop_level:.6f}")
                if precio_actual <= stop_level:
                    ejecutar_venta(ticker_yahoo, pos["qty"], "TRAILING STOP", ticker_pionex)
            else:
                ahora = datetime.now()
                ultimo = ultimo_analisis.get(ticker_yahoo)
                if ultimo:
                    tiempo_desde_analisis = (ahora - datetime.fromisoformat(ultimo)).total_seconds()
                    if tiempo_desde_analisis < TIEMPO_ANALISIS:
                        minutos_restantes = int((TIEMPO_ANALISIS - tiempo_desde_analisis) / 60)
                        print(f"💤 {ticker_yahoo} YA ANALIZADA. Esperando {minutos_restantes} mins.")
                        continue 
                decision = analizar_entrada(ticker_yahoo, resumen_tecnico)
                print(f"🧠 Decisión para {ticker_yahoo}: {decision}")
                ultimo_analisis[ticker_yahoo] = ahora.isoformat()
                guardar_json(ARCHIVO_ULTIMO_ANALISIS, ultimo_analisis)
                if "COMPRAR" in decision:
                    try:
                        cantidad_a_invertir = max(saldo_usdt * PORCENTAJE_RIESGO_POR_OPERACION, MINIMO_USDT_POR_COMPRA)
                        ejecutar_compra(ticker_yahoo, precio_actual, cantidad_a_invertir, min_compra_esta_moneda, ticker_pionex)
                    except Exception as e: 
                        print(f"❌ Error en el proceso de compra: {e}")
            time.sleep(1)
        hora_proximo_ciclo = (datetime.now() + timedelta(seconds=TIEMPO_VIGIA)).strftime("%H:%M:%S")
        print(f"\n⏳ Ciclo terminado. Esperando {TIEMPO_VIGIA/60} minutos...")
        print(f"🕒 Próximo chequeo: {hora_proximo_ciclo}\n")
        time.sleep(TIEMPO_VIGIA)