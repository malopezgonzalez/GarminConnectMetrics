import io, os, zipfile

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import fitdecode
from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator

FECHA = None              # None = hoy. Para otro día: "2026-12-23"
ZONA = "Europe/Madrid"    # tu zona horaria
UMBRAL_NOTIFICADO = 167   # último umbral (ppm) que diste a tu entrenador

RITMO_UMBRAL = "4’00”"      # manual: actualízalo cuando cambie
POTENCIA_UMBRAL = None    # None = la del reloj; o un número, p. ej. 300

BAJA = {"RECOVERY", "AEROBIC_BASE", "BASE"}
ALTA = {"TEMPO", "LACTATE_THRESHOLD", "THRESHOLD", "VO2MAX"}
ANAEROBICA = {"ANAEROBIC_CAPACITY", "SPEED", "SPRINT"}


def ver(v, unidad=""):
    return "—" if v is None else f"{v}{unidad}"


def hm(s):
    return "—" if s is None else f"{s // 3600}h {s % 3600 // 60:02d}m"


def intentar(funcion, *args):
    try:
        return funcion(*args) or {}
    except Exception as e:
        print(f"(Aviso: no se pudo leer {funcion.__name__}: {e})")
        return {}


def leer_fit(contenido):
    r = {"fc_final": None, "horas": None, "vo2": None, "umbral": None, "potencia": None, "fin": None}
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        nombre = next((n for n in z.namelist() if n.lower().endswith(".fit")), None)
        if nombre is None:
            return r
        datos = z.read(nombre)
    with fitdecode.FitReader(io.BytesIO(datos)) as fit:
        for f in fit:
            if not isinstance(f, fitdecode.FitDataMessage):
                continue
            if f.name == "record":
                if f.has_field("heart_rate") and f.get_value("heart_rate") is not None:
                    r["fc_final"] = f.get_value("heart_rate")
                if f.has_field("timestamp"):
                    r["fin"] = f.get_value("timestamp")
            elif f.name == "zones_target" and f.has_field("threshold_heart_rate"):
                r["umbral"] = f.get_value("threshold_heart_rate")
                if f.has_field("functional_threshold_power"):
                    r["potencia"] = f.get_value("functional_threshold_power")
            elif f.global_mesg_num == 140:  # mensaje no documentado
                m = {c.def_num: c.value for c in f.fields}
                if isinstance(m.get(9), int):
                    r["horas"] = m[9] / 60
                if isinstance(m.get(7), int) and m[7] > 0:
                    r["vo2"] = round(m[7] * 3.5 / 65536, 1)
    return r


def linea_ul(ppm, vatios):
    w = POTENCIA_UMBRAL or vatios
    return f"!!! UL: {RITMO_UMBRAL}/{ver(ppm)}ppm/{ver(w)}W"


def dia_de(a):
    return date.fromisoformat(a["startTimeLocal"][:10])


def carga(a):
    return a.get("activityTrainingLoad") or 0


hoy = datetime.now(ZoneInfo(ZONA)).date()
clave = os.environ["GARMIN_PERSONAL_API_KEY"].strip()
print(f"Generado: {datetime.now(ZoneInfo(ZONA)):%d/%m %H:%M}")
with PersonalApiAuthenticator() as auth:
    token = auth.obtain_token(clave)

with GarminPersonalApiClient(token.access_token) as cliente:
    hist = cliente.search_activities(
        limit=500, start_date=(hoy - timedelta(days=200)).isoformat(),
        end_date=hoy.isoformat())
    if not hist:
        raise SystemExit("No hay actividades en los últimos 200 días.")
    hist.sort(key=lambda a: a["startTimeGMT"])

    dia = date.fromisoformat(FECHA) if FECHA else hoy
    if not any(dia_de(a) == dia for a in hist):
        anteriores = [dia_de(a) for a in hist if dia_de(a) <= dia]
        dia = max(anteriores) if anteriores else dia_de(hist[-1])
        print(f"Sin actividades en la fecha pedida: muestro el {dia}")

    fichas = []
    for a in [a for a in hist if dia_de(a) == dia]:
        resumen = cliente.get_activity(a["activityId"]).get("summaryDTO") or {}
        fit = leer_fit(cliente.download_activity(a["activityId"]))
        fichas.append((a, resumen, fit))
    ultimo = leer_fit(cliente.download_activity(hist[-1]["activityId"]))

    try:
        zonas = {z.get("sport"): z.get("lactateThresholdHeartRateUsed")
                 for z in cliente.get_heart_rate_zones()}
    except Exception as e:
        print(f"(Aviso: no se pudieron leer las zonas: {e})")
        zonas = {}
    sueno = intentar(cliente.get_daily_sleep, hoy.isoformat())
    vfc = intentar(cliente.get_daily_hrv, hoy.isoformat()).get("hrvSummary") or {}
    fc = intentar(cliente.get_daily_heart_rate, hoy.isoformat())

# ---------- 1. Por actividad ----------
umbral = zonas.get("RUNNING") or zonas.get("DEFAULT")
umbral_bici = zonas.get("CYCLING")

for a, resumen, fit in fichas:
    print(f"\n=== {a['startTimeLocal'][11:16]} · {a.get('activityName', 'Actividad')} ({dia}) ===")
    caida = resumen.get("recoveryHeartRate")
    if caida is not None and fit["fc_final"] is not None:
        print(f"FCR: {fit['fc_final'] - caida}/{caida}")
    else:
        print("FCR: —")
    print("Recuperación:", "—" if fit["horas"] is None else f"{round(fit['horas'])}h")
    print(linea_ul(fit["umbral"], fit["potencia"]))
    print("!!! VO2max:", "—" if fit["vo2"] is None else round(fit["vo2"]))
    print("FC máxima:", ver(resumen.get("maxHR") and round(resumen["maxHR"]), " ppm"))

print("\n=== Umbral de lactato actual ===")
print(linea_ul(umbral, ultimo["potencia"]))
print("Umbral bici:", ver(umbral_bici, " ppm"))
if umbral and UMBRAL_NOTIFICADO and umbral != UMBRAL_NOTIFICADO:
    print(f"*** HA CAMBIADO ({UMBRAL_NOTIFICADO} -> {umbral}): avisa a tu entrenador ***")

# ---------- 2. Resto de métricas ----------
print(f"\n=== Hoy {hoy} ===")
if ultimo["horas"] is not None and ultimo["fin"] is not None:
    pasadas = (datetime.now(timezone.utc) - ultimo["fin"]).total_seconds() / 3600
    print(f"Recuperación restante (estimada): {max(0, ultimo['horas'] - pasadas):.1f} h")
vo2_dia = ultimo["vo2"] or next((f["vo2"] for _, _, f in reversed(fichas) if f["vo2"]), None)
print("VO2 máx.:", ver(vo2_dia))
print("FC en reposo:", ver(fc.get("restingHeartRate"), " ppm"))
puntos = ((sueno.get("sleepScores") or {}).get("overall") or {}).get("value")
print("Sueño:", ver(puntos), "·", hm(sueno.get("sleepTimeSeconds")))
print("  Profundo", hm(sueno.get("deepSleepSeconds")), "· Ligero", hm(sueno.get("lightSleepSeconds")),
      "· REM", hm(sueno.get("remSleepSeconds")), "· Despierto", hm(sueno.get("awakeSleepSeconds")))
print("VFC:", ver(vfc.get("status")), "· 7 días", ver(vfc.get("weeklyAvg"), " ms"),
      "· anoche", ver(vfc.get("lastNightAvg"), " ms"))

diaria = [0] * 201
for a in hist:
    n = (hoy - dia_de(a)).days
    if 0 <= n <= 200:
        diaria[n] += carga(a)
c = 0
for n in range(200, -1, -1):
    c += (diaria[n] - c) / 28
cronica = c * 7
aguda = sum(diaria[n] * (10 - n) / 10 for n in range(10)) * 7 / 5.5
print(f"Carga aguda/crónica (estimada): {aguda:.0f}/{cronica:.0f}")
if cronica:
    print(f"Proporción: {int(aguda / cronica * 10) / 10}")

foco = {"Anaeróbica": 0, "Aeróbica alta": 0, "Aeróbica baja": 0}
for a in hist:
    if 0 <= (hoy - dia_de(a)).days < 28:
        e = a.get("trainingEffectLabel")
        for nombre, etiquetas in [("Anaeróbica", ANAEROBICA), ("Aeróbica alta", ALTA),
                                  ("Aeróbica baja", BAJA)]:
            if e in etiquetas:
                foco[nombre] += carga(a)
print("Foco de carga (28 días):", " · ".join(f"{k} {v:.0f}" for k, v in foco.items()))
