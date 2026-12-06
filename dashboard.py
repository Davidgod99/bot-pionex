import streamlit as st
import pandas as pd
import json
import os
import yfinance as yf
import plotly.graph_objects as go
from pionex_python import Account
from dotenv import load_dotenv
from streamlit_autorefresh import st_autorefresh
import logging
import zipfile
import io

logging.getLogger('yfinance').setLevel(logging.CRITICAL)

# --- 1. Configuración de la página ---
st.set_page_config(page_title="Centro de Mando - Pionex", page_icon="🤖", layout="wide")
st_autorefresh(interval=60000, limit=None, key="auto_refresh")

# --- 2. Cargar claves y conexiones ---
load_dotenv()
pionex_key = os.getenv("PIONEX_API_KEY")
pionex_secret = os.getenv("PIONEX_SECRET_KEY")

try:
    account_client = Account(pionex_key, pionex_secret)
    balances = account_client.get_balance_dict()
    saldo_usdt = float(balances.get('USDT', {}).get('free', 0.0))
except:
    saldo_usdt = 0.0

# --- 3. Cargar Datos (Desde la carpeta 'datos') ---
CARPETA_DATOS = "datos"

def cargar_json(archivo):
    ruta = os.path.join(CARPETA_DATOS, archivo)
    if os.path.exists(ruta):
        with open(ruta, "r") as f: return json.load(f)
    return {}

posiciones = cargar_json("posiciones_pionex.json")

try:
    df_ops = pd.read_csv(os.path.join(CARPETA_DATOS, "operaciones_pionex.csv"))
except:
    df_ops = pd.DataFrame()

try:
    df_historico = pd.read_csv(os.path.join(CARPETA_DATOS, "historico_cartera.csv"))
except:
    df_historico = pd.DataFrame()

bot_pausado = os.path.exists(os.path.join(CARPETA_DATOS, "pausa_pionex.txt"))

try:
    with open(os.path.join(CARPETA_DATOS, "estado_diario_pionex.json"), "r") as f:
        estado_diario = json.load(f)
    saldo_inicial = estado_diario.get("valor_inicial", 90.0)
except:
    saldo_inicial = 90.0

# Calcular valor total de la cartera y PnL
valor_total_cartera = saldo_usdt
detalles_posiciones = []

for ticker, datos in posiciones.items():
    try:
        df_price = yf.download(ticker, period="1d", interval="4h", progress=False)
        entrada = datos['precio_entrada']
        maximo = datos['precio_maximo']
        qty = datos.get('qty', 0.0)
        if qty == 0: qty = 3.0 / entrada
            
        if df_price.empty:
            precio_actual = 0.0
            pnl_str = "N/A (Sin datos)"
            valor_actual = 0.0 
        else:
            if isinstance(df_price.columns, pd.MultiIndex): df_price.columns = df_price.columns.get_level_values(0)
            precio_actual = float(df_price['Close'].iloc[-1])
            valor_actual = precio_actual * qty
            pnl_moneda = ((precio_actual - entrada) / entrada) * 100
            pnl_str = pnl_moneda
            
        valor_total_cartera += valor_actual
        stop_loss = maximo * 0.97
        
        detalles_posiciones.append({
            "Moneda": ticker.replace("-USD", ""),
            "Precio Entrada": f"${entrada:.6f}",
            "Precio Actual": f"${precio_actual:.6f}" if precio_actual > 0 else "N/A",
            "Stop-Loss (3%)": f"${stop_loss:.6f}",
            "PnL (%)": pnl_str
        })
    except Exception as e: 
        pass

pnl_total = valor_total_cartera - saldo_inicial
pnl_total_pct = (pnl_total / saldo_inicial) * 100 if saldo_inicial > 0 else 0

# --- 4. Métricas de Calidad ---
win_rate = 0.0
profit_factor = 0.0
total_ops = 0

if not df_ops.empty and "Resultado_%" in df_ops.columns:
    df_ventas = df_ops[df_ops["Accion"] == "VENTA"].copy()
    if not df_ventas.empty:
        df_ventas["Resultado_Num"] = df_ventas["Resultado_%"].str.replace("%", "").astype(float)
        total_ops = len(df_ventas)
        ops_ganadoras = df_ventas[df_ventas["Resultado_Num"] > 0]
        ops_perdedoras = df_ventas[df_ventas["Resultado_Num"] <= 0]
        
        win_rate = (len(ops_ganadoras) / total_ops) * 100 if total_ops > 0 else 0.0
        ganancias = ops_ganadoras["Resultado_Num"].sum()
        perdidas = abs(ops_perdedoras["Resultado_Num"].sum())
        profit_factor = ganancias / perdidas if perdidas > 0 else (ganancias if ganancias > 0 else 0.0)

# --- 5. Header y Métricas ---
st.title("🤖 Centro de Mando - Vigía Cripto (Pionex)")

if bot_pausado:
    st.error("🔴 EL BOT ESTÁ PAUSADO.")
else:
    st.success("🟢 EL BOT ESTÁ ACTIVO Y VIGILANDO EL MERCADO.")

col1, col2, col3, col4, col5 = st.columns(5)
col1.metric("💵 Efectivo (USDT)", f"${saldo_usdt:.2f}")
col2.metric("📈 Valor Cartera", f"${valor_total_cartera:.2f}")
col3.metric("📊 PnL Total", f"${pnl_total:.2f}", f"{pnl_total_pct:.2f}%")
col4.metric("🔄 Operaciones", len(df_ops))
col5.metric("👀 Posiciones", len(posiciones))

col_q1, col_q2, col_q3 = st.columns(3)
col_q1.metric("🎯 Win Rate", f"{win_rate:.1f}%")
col_q2.metric("⚖️ Profit Factor", f"{profit_factor:.2f}")
col_q3.metric("📊 Total Op. Cerradas", total_ops)

st.divider()

# --- 6. Equity Curve ---
st.subheader("📈 Equity Curve (Evolución de la Cartera)")
if not df_historico.empty:
    df_historico["Fecha"] = pd.to_datetime(df_historico["Fecha"])
    st.line_chart(df_historico.set_index("Fecha")["Valor_Total"], color="#00FF00")
else:
    st.info("Aún no hay suficientes datos históricos.")

st.divider()

# --- 7. Botón de Descarga (El salvavidas) ---
st.subheader("💾 Sincronización con tu PC")
st.write("Descarga la carpeta `datos` para llevarla a tu ordenador si quieres encender el bot en local.")
if st.button("📥 Descargar datos para PC (ZIP)"):
    memory_file = io.BytesIO()
    with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(CARPETA_DATOS):
            for file in files:
                zipf.write(os.path.join(root, file), arcname=file)
    memory_file.seek(0)
    st.download_button(
        label="Haz clic aquí para descargar",
        data=memory_file,
        file_name="datos_bot.zip",
        mime="application/zip"
    )

st.divider()

# --- 8. Tabla de Posiciones ---
st.subheader("👀 Posiciones Abiertas (En Tiempo Real)")
if detalles_posiciones:
    df_pos = pd.DataFrame(detalles_posiciones)
    def color_pnl(val):
        if isinstance(val, str): return ''
        color = 'green' if val >= 0 else 'red'
        return f'color: {color}'
    df_pos["PnL (%)"] = df_pos["PnL (%)"].apply(lambda x: f"{x:.2f}%" if isinstance(x, (int, float)) else x)
    st.dataframe(df_pos.style.map(color_pnl, subset=['PnL (%)']), width="stretch", hide_index=True)
else:
    st.info("No hay posiciones abiertas. El bot está buscando oportunidades.")

st.divider()

# --- 9. Historial ---
st.subheader("📊 Historial de Operaciones")
if not df_ops.empty:
    st.dataframe(df_ops.sort_values(by="Fecha", ascending=False), width="stretch", height=250)