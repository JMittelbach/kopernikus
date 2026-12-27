"""The sky as it is today, for the playful extras: the Moon's phase, the equinoxes and
solstices, and where the planets stand around the Sun.

Low-precision formulas: the Moon's phase and the seasons come out within an hour or so,
the planets within a fraction of a degree. Plenty for a picture. web/mascot.js computes
the same in JavaScript, and the planets' elements reach it through mascot.art()."""

import math
from datetime import date, datetime, timedelta

J2000 = 2451545.0           # Julian date of 2000-01-01 12:00 TT
ELONGATION_PER_DAY = 12.190749   # the Moon's mean motion away from the Sun, degrees a day


def julian(when: datetime) -> float:
    """Julian date of a moment. A naive datetime is local time, as datetime.now() gives it."""
    return when.timestamp() / 86400.0 + 2440587.5


def _sun(d: float) -> float:
    """Apparent ecliptic longitude of the Sun (degrees), d days after J2000.0."""
    g = math.radians(357.529 + 0.98560028 * d)
    return (280.459 + 0.98564736 * d + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360


def _moon(d: float) -> float:
    """Ecliptic longitude of the Moon (degrees) from its six largest terms."""
    mm = math.radians(134.963 + 13.064993 * d)      # the Moon's mean anomaly
    dd = math.radians(297.850 + 12.190749 * d)      # mean elongation
    f = math.radians(93.272 + 13.229350 * d)        # argument of latitude
    g = math.radians(357.529 + 0.98560028 * d)      # the Sun's mean anomaly
    return (218.316 + 13.176396 * d + 6.289 * math.sin(mm) - 1.274 * math.sin(mm - 2 * dd)
            + 0.658 * math.sin(2 * dd) + 0.214 * math.sin(2 * mm) - 0.186 * math.sin(g)
            - 0.114 * math.sin(2 * f)) % 360


def sun_longitude(when: datetime | None = None) -> float:
    return _sun(julian(when or datetime.now()) - J2000)


def elongation(when: datetime | None = None) -> float:
    """How far the Moon stands east of the Sun: 0 new, 90 first quarter, 180 full, 270 last quarter."""
    d = julian(when or datetime.now()) - J2000
    return (_moon(d) - _sun(d)) % 360


PHASES = ("New Moon", "Waxing Crescent", "First Quarter", "Waxing Gibbous", "Full Moon",
          "Waning Gibbous", "Last Quarter", "Waning Crescent")


def moon_phase(when: datetime | None = None) -> dict:
    """The Moon tonight: its elongation, the lit share of its disc (0 to 1), whether it
    waxes, the name of the phase and roughly how many days until it is full."""
    e = elongation(when)
    return {"elongation": e, "lit": (1 - math.cos(math.radians(e))) / 2, "waxing": e < 180,
            "name": PHASES[int(((e + 22.5) % 360) // 45)],
            "days_to_full": ((180 - e) % 360) / ELONGATION_PER_DAY}


def moon_note(when: datetime | None = None) -> str:
    """Tonight's Moon in a sentence (/moon, and a click on the web app's Moon)."""
    p = moon_phase(when)
    d = round(p["days_to_full"])
    soon = ("It is full about now." if d == 0 or d >= 30 else "It was full yesterday." if d == 29
            else "Full Moon tomorrow." if d == 1 else f"Full Moon in about {d} days.")
    return f"{p['name']}, {round(p['lit'] * 100)}% lit. {soon}"


def _midnights(day: date) -> tuple:
    start = datetime(day.year, day.month, day.day)
    return start, start + timedelta(days=1)


def _crossed(a: float, b: float, mark: float) -> bool:
    """Did an angle that grows less than a turn a day go from a to b past mark?"""
    if b < a:
        b += 360
    return a < mark <= b or a < mark + 360 <= b


def moon_on(day: date) -> str | None:
    """"fullmoon" or "newmoon" when the Moon is full or new during this local day."""
    t0, t1 = _midnights(day)
    e0, e1 = elongation(t0), elongation(t1)
    if _crossed(e0, e1, 180):
        return "fullmoon"
    if _crossed(e0, e1, 0):
        return "newmoon"
    return None


SEASONS = ((0, "equinox_march"), (90, "solstice_june"), (180, "equinox_september"),
           (270, "solstice_december"))


def season_on(day: date) -> str | None:
    """The equinox or solstice that falls on this local day, if one does."""
    t0, t1 = _midnights(day)
    l0, l1 = sun_longitude(t0), sun_longitude(t1)
    for mark, name in SEASONS:
        if _crossed(l0, l1, mark):
            return name
    return None


# Where the planets are: Keplerian elements at J2000.0 and their change per century, from
# E. M. Standish, "Keplerian Elements for Approximate Positions of the Major Planets" (JPL,
# Table 1, valid 1800 to 2050): semi-major axis (AU), eccentricity, inclination, mean
# longitude, longitude of perihelion, longitude of the ascending node (degrees, J2000
# ecliptic). "Earth" is the Earth-Moon barycenter. Only the planets Copernicus knew.
PLANETS = {
    "Mercury": ((0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593),
                (0.00000037, 0.00001906, -0.00594749, 149472.67411175, 0.16047689, -0.12534081)),
    "Venus": ((0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255),
              (0.00000390, -0.00004107, -0.00078890, 58517.81538729, 0.00268329, -0.27769418)),
    "Earth": ((1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0),
              (0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0)),
    "Mars": ((1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891),
             (0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343)),
    "Jupiter": ((5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909),
                (-0.00011607, -0.00013253, -0.00183714, 3034.74612775, 0.21252668, 0.20469106)),
    "Saturn": ((9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448),
               (-0.00125060, -0.00050991, 0.00193609, 1222.49362201, -0.41897216, -0.28867794)),
}


def heliocentric(when: datetime | None = None) -> dict:
    """Each planet's heliocentric ecliptic longitude in degrees (J2000), counterclockwise
    as seen from above the Earth's north pole."""
    t = (julian(when or datetime.now()) - J2000) / 36525
    out = {}
    for name, (base, rate) in PLANETS.items():
        a, e, inc, lon, peri, node = (v + r * t for v, r in zip(base, rate))
        m = (lon - peri + 180) % 360 - 180          # mean anomaly, -180 to 180
        estar = math.degrees(e)
        ea = m + estar * math.sin(math.radians(m))   # Kepler's equation, by Newton's method
        for _ in range(30):
            de = (m - (ea - estar * math.sin(math.radians(ea)))) / (1 - e * math.cos(math.radians(ea)))
            ea += de
            if abs(de) < 1e-9:
                break
        xp = a * (math.cos(math.radians(ea)) - e)
        yp = a * math.sqrt(1 - e * e) * math.sin(math.radians(ea))
        w, o, i = math.radians(peri - node), math.radians(node), math.radians(inc)
        x = ((math.cos(w) * math.cos(o) - math.sin(w) * math.sin(o) * math.cos(i)) * xp
             + (-math.sin(w) * math.cos(o) - math.cos(w) * math.sin(o) * math.cos(i)) * yp)
        y = ((math.cos(w) * math.sin(o) + math.sin(w) * math.cos(o) * math.cos(i)) * xp
             + (-math.sin(w) * math.sin(o) + math.cos(w) * math.cos(o) * math.cos(i)) * yp)
        out[name] = math.degrees(math.atan2(y, x)) % 360
    return out
