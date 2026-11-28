#!/usr/bin/env python3
"""
Registro de reservas de la pista de pádel Escalonia-Mirto.

La web solo muestra hoy y mañana, así que este script se ejecuta varias
veces al día para ir acumulando el histórico.

Uso:      python padel_tracker.py
Genera:   reservas.csv       todas las franjas vistas, libres y reservadas
          cambios.csv        registro de cada cambio (reservas y anulaciones)
          estado.csv         hora de la última comprobación
          ranking.csv        viviendas ordenadas por número de reservas
          franjas.csv        qué franjas de pista se llenan más
          horas_reserva.csv  a qué hora del día se hacen las reservas
"""
import csv
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

URL = "https://padel.cpescaloniamirto.es/"
BASE = Path(__file__).resolve().parent
RESERVAS = BASE / "reservas.csv"
RANKING = BASE / "ranking.csv"
FRANJAS = BASE / "franjas.csv"
HORAS = BASE / "horas_reserva.csv"
CAMBIOS = BASE / "cambios.csv"
ESTADO = BASE / "estado.csv"
TZ = ZoneInfo("Europe/Madrid")

MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
         "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
         "noviembre": 11, "diciembre": 12}
FINDE = {"sábado", "sabado", "domingo"}

RE_FECHA = re.compile(
    r"^(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo),?\s+(\d{1,2})\s+de\s+([a-záéíóú]+)",
    re.I)
RE_HORA = re.compile(r"^(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})$")
# Formato de reserva visto en la web: "P8 1-3" (portal, piso-puerta).
RE_RESERVA = re.compile(r"^P\s?\d+\s+\S+")

# "antes" = estado anterior de la franja. Si era LIBRE y ahora está reservada,
# "detectado" indica (aproximadamente) cuándo se hizo la reserva.
CAMPOS = ["fecha", "dia_semana", "inicio", "fin", "minutos", "estado", "antes", "detectado"]
CAMPOS_CAMBIOS = ["fecha", "dia_semana", "inicio", "fin", "antes", "estado", "detectado"]


def inferir_fecha(dia, mes, hoy):
    """La web no da el año: se usa el actual, salvo en el cambio de año."""
    f = date(hoy.year, mes, dia)
    if (f - hoy).days < -180:  # hoy 31-dic y la web muestra 1-ene
        f = date(hoy.year + 1, mes, dia)
    return f


def parsear(html, hoy):
    texto = BeautifulSoup(html, "html.parser").get_text("\n")
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]

    slots, fecha, dia_semana, franja = [], None, None, None

    def avisar_pendiente():
        if franja:
            print(f"AVISO: franja sin estado reconocido {fecha} {franja[0]}", file=sys.stderr)

    for l in lineas:
        m = RE_FECHA.match(l)
        if m:
            avisar_pendiente()
            mes = MESES.get(m.group(3).lower())
            fecha = inferir_fecha(int(m.group(2)), mes, hoy) if mes else None
            dia_semana, franja = m.group(1).lower(), None
            continue

        m = RE_HORA.match(l)
        if m and fecha:
            avisar_pendiente()
            h1, m1, h2, m2 = map(int, m.groups())
            franja = (f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}", (h2 * 60 + m2) - (h1 * 60 + m1))
            continue

        if not franja:
            continue
        if l.upper() == "LIBRE":
            estado = "LIBRE"
        elif RE_RESERVA.match(l):
            estado = re.sub(r"\s+", " ", l)
        else:
            continue  # temperatura, previsión del tiempo, etc.

        slots.append({"fecha": fecha.isoformat(), "dia_semana": dia_semana,
                      "inicio": franja[0], "fin": franja[1], "minutos": franja[2],
                      "estado": estado})
        franja = None

    avisar_pendiente()
    return slots


def cargar():
    if not RESERVAS.exists():
        return {}
    with RESERVAS.open(newline="", encoding="utf-8") as f:
        return {(r["fecha"], r["inicio"]): r for r in csv.DictReader(f)}


def guardar(registro):
    filas = sorted(registro.values(), key=lambda r: (r["fecha"], r["inicio"]))
    with RESERVAS.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS, extrasaction="ignore")
        w.writeheader()
        w.writerows(filas)


def escribir(ruta, cabecera, filas):
    with ruta.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cabecera)
        w.writerows(filas)


def generar_ranking(registro):
    stats = defaultdict(lambda: {"reservas": 0, "minutos": 0, "franjas": Counter(),
                                 "dias": Counter(), "ultima": ""})
    for r in registro.values():
        if r["estado"] == "LIBRE":
            continue
        s = stats[r["estado"]]
        s["reservas"] += 1
        s["minutos"] += int(r["minutos"])
        s["franjas"][r["inicio"]] += 1
        s["dias"][r["dia_semana"]] += 1
        s["ultima"] = max(s["ultima"], r["fecha"])

    orden = sorted(stats.items(), key=lambda kv: (-kv[1]["reservas"], -kv[1]["minutos"]))
    escribir(RANKING,
             ["vivienda", "reservas", "horas", "franja_habitual", "dia_habitual", "ultima_reserva"],
             [[viv, s["reservas"], round(s["minutos"] / 60, 1),
               s["franjas"].most_common(1)[0][0], s["dias"].most_common(1)[0][0], s["ultima"]]
              for viv, s in orden])

    print("RANKING DE VIVIENDAS")
    print(f"{'Vivienda':<12}{'Reservas':>9}{'Horas':>8}")
    for viv, s in orden[:15]:
        print(f"{viv:<12}{s['reservas']:>9}{s['minutos'] / 60:>8.1f}")


def generar_franjas(registro, hoy):
    """Ocupación de cada franja de pista. Solo días ya terminados."""
    stats = defaultdict(lambda: [0, 0])  # días vistos, días reservada
    for r in registro.values():
        if r["fecha"] >= hoy.isoformat():
            continue
        tipo = "fin de semana" if r["dia_semana"] in FINDE else "laborable"
        k = (tipo, f"{r['inicio']}-{r['fin']}")
        stats[k][0] += 1
        stats[k][1] += r["estado"] != "LIBRE"

    orden = sorted(stats.items(), key=lambda kv: (-kv[1][1] / kv[1][0], -kv[1][1]))
    escribir(FRANJAS, ["tipo_dia", "franja", "dias_vistos", "dias_reservada", "ocupacion_%"],
             [[t, fr, v, res, round(100 * res / v)] for (t, fr), (v, res) in orden])

    print("\nFRANJAS MÁS OCUPADAS")
    for (t, fr), (v, res) in orden[:10]:
        print(f"{t:<14}{fr:<14}{round(100 * res / v):>4}%  ({res}/{v} días)")


def generar_horas_reserva(registro):
    """Cuándo se hacen las reservas: franjas que pasaron de LIBRE a reservadas."""
    tramos = Counter()
    for r in registro.values():
        if r["estado"] != "LIBRE" and r.get("antes") and r.get("detectado"):
            h, m = map(int, r["detectado"][11:16].split(":"))
            tramos[(h, 0 if m < 30 else 30)] += 1

    total = sum(tramos.values())
    filas = []
    for (h, m), n in sorted(tramos.items()):
        fin_h, fin_m = (h, 30) if m == 0 else (h + 1, 0)
        filas.append([f"{h:02d}:{m:02d}-{fin_h:02d}:{fin_m:02d}", n, round(100 * n / total)])
    escribir(HORAS, ["tramo_horario", "reservas_hechas", "porcentaje_%"], filas)

    print("\nA QUÉ HORA SE RESERVA")
    for tramo, n, pct in filas:
        print(f"{tramo:<14}{n:>4}  {'█' * (pct // 4)} {pct}%")


def main():
    ahora = datetime.now(TZ)
    r = requests.get(URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()

    slots = parsear(r.text, ahora.date())
    if not slots:
        sys.exit("No se ha encontrado ninguna franja: puede que la web haya cambiado de formato.")

    registro = cargar()
    detectado = ahora.strftime("%Y-%m-%d %H:%M")
    eventos = []
    for s in slots:
        clave = (s["fecha"], s["inicio"])
        previo = registro.get(clave)
        # Solo se reescribe si el estado cambia (nueva reserva, anulación...)
        if previo is None or previo["estado"] != s["estado"]:
            s["antes"] = previo["estado"] if previo else ""
            s["detectado"] = detectado
            registro[clave] = s
            eventos.append(s)

    guardar(registro)

    # Registro histórico de cambios: no se sobrescribe nunca, solo se añade.
    if eventos:
        nuevo = not CAMBIOS.exists()
        with CAMBIOS.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=CAMPOS_CAMBIOS, extrasaction="ignore")
            if nuevo:
                w.writeheader()
            w.writerows(eventos)

    # Hora de la última comprobación, para saber que el sistema sigue vivo.
    escribir(ESTADO, ["ultima_comprobacion", "franjas_leidas", "reservadas_ahora"],
             [[detectado, len(slots), sum(s["estado"] != "LIBRE" for s in slots)]])

    print(f"{len(slots)} franjas leídas, {len(eventos)} cambios.\n")
    generar_ranking(registro)
    generar_franjas(registro, ahora.date())
    generar_horas_reserva(registro)


if __name__ == "__main__":
    main()
