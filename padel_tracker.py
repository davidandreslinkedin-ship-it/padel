#!/usr/bin/env python3
"""
Registro de reservas de la pista de pádel Escalonia-Mirto.

La web solo muestra hoy y mañana, así que este script hay que ejecutarlo
a diario para ir acumulando el histórico.

Uso:      python padel_tracker.py
Genera:   reservas.csv  (todas las franjas vistas, libres y reservadas)
          ranking.csv   (viviendas ordenadas por número de reservas)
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
TZ = ZoneInfo("Europe/Madrid")

MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
         "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
         "noviembre": 11, "diciembre": 12}

RE_FECHA = re.compile(
    r"^(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo),?\s+(\d{1,2})\s+de\s+([a-záéíóú]+)",
    re.I)
RE_HORA = re.compile(r"^(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})$")
# Formato de reserva visto en la web: "P8 1-3" (portal, piso-puerta).
# Si aparece otro formato, basta con ampliar este patrón.
RE_RESERVA = re.compile(r"^P\s?\d+\s+\S+")

CAMPOS = ["fecha", "dia_semana", "inicio", "fin", "minutos", "estado", "detectado"]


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
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        w.writeheader()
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
    with RANKING.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["vivienda", "reservas", "horas", "franja_habitual", "dia_habitual", "ultima_reserva"])
        for viv, s in orden:
            w.writerow([viv, s["reservas"], round(s["minutos"] / 60, 1),
                        s["franjas"].most_common(1)[0][0], s["dias"].most_common(1)[0][0],
                        s["ultima"]])

    print(f"{'Vivienda':<12}{'Reservas':>9}{'Horas':>8}")
    for viv, s in orden[:15]:
        print(f"{viv:<12}{s['reservas']:>9}{s['minutos'] / 60:>8.1f}")


def main():
    ahora = datetime.now(TZ)
    r = requests.get(URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()

    slots = parsear(r.text, ahora.date())
    if not slots:
        sys.exit("No se ha encontrado ninguna franja: puede que la web haya cambiado de formato.")

    registro = cargar()
    detectado = ahora.strftime("%Y-%m-%d %H:%M")
    cambios = 0
    for s in slots:
        clave = (s["fecha"], s["inicio"])
        previo = registro.get(clave)
        # Solo se reescribe si el estado cambia (nueva reserva, anulación...)
        if previo is None or previo["estado"] != s["estado"]:
            s["detectado"] = detectado
            registro[clave] = s
            cambios += 1

    guardar(registro)
    print(f"{len(slots)} franjas leídas, {cambios} cambios.\n")
    generar_ranking(registro)


if __name__ == "__main__":
    main()
