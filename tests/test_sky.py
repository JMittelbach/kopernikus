"""The sky as it is (kopernikus/sky.py): the Moon's phase, the equinoxes and solstices and
where the planets stand, checked against known events; and the easter eggs built on it."""
import datetime as dt
import re
import unittest

from kopernikus import mascot, sky
from kopernikus.tui_render import Look, Renderer

UTC = dt.timezone.utc


def at(*args):
    return dt.datetime(*args, tzinfo=UTC)


def gap(a, b):
    """The angle between two longitudes, in degrees."""
    return abs((a - b + 180) % 360 - 180)


def local_day(when):
    """The day an instant falls on here (moon_on and season_on count local days)."""
    return when.astimezone().date()


# Known instants (UTC): eclipses at greatest eclipse, the 2026 equinoxes and solstices.
LUNAR_ECLIPSES = [at(2026, 3, 3, 11, 33), at(2026, 8, 28, 4, 13)]           # full Moon
SOLAR_ECLIPSES = [at(2026, 8, 12, 17, 46), at(2027, 8, 2, 10, 7)]           # new Moon
SEASONS_2026 = [(at(2026, 3, 20, 14, 46), 0, "equinox_march"), (at(2026, 6, 21, 8, 24), 90, "solstice_june"),
                (at(2026, 9, 23, 0, 5), 180, "equinox_september"), (at(2026, 12, 21, 20, 50), 270, "solstice_december")]


class MoonTest(unittest.TestCase):
    def test_eclipses_fall_on_full_and_new_moon(self):
        for when in LUNAR_ECLIPSES:
            self.assertLess(gap(sky.elongation(when), 180), 1.5, when)
        for when in SOLAR_ECLIPSES:
            self.assertLess(gap(sky.elongation(when), 0), 1.5, when)

    def test_the_phase_its_name_and_its_light(self):
        full = sky.moon_phase(LUNAR_ECLIPSES[0])
        self.assertEqual(full["name"], "Full Moon")
        self.assertGreater(full["lit"], 0.99)
        self.assertLess(min(full["days_to_full"], 29.53 - full["days_to_full"]), 0.2)
        new = sky.moon_phase(SOLAR_ECLIPSES[1])
        self.assertEqual(new["name"], "New Moon")
        self.assertLess(new["lit"], 0.01)
        self.assertAlmostEqual(new["days_to_full"], 14.8, delta=0.6)
        week = sky.moon_phase(SOLAR_ECLIPSES[1] + dt.timedelta(days=7.4))
        self.assertEqual((week["name"], week["waxing"]), ("First Quarter", True))
        self.assertAlmostEqual(week["lit"], 0.5, delta=0.15)
        later = sky.moon_phase(SOLAR_ECLIPSES[1] + dt.timedelta(days=22.1))
        self.assertEqual((later["name"], later["waxing"]), ("Last Quarter", False))
        names = {sky.moon_phase(SOLAR_ECLIPSES[1] + dt.timedelta(days=k)).get("name") for k in range(30)}
        self.assertEqual(names, set(sky.PHASES))

    def test_full_and_new_moon_days(self):
        self.assertEqual(sky.moon_on(local_day(LUNAR_ECLIPSES[0])), "fullmoon")
        self.assertEqual(sky.moon_on(local_day(SOLAR_ECLIPSES[1])), "newmoon")
        self.assertIsNone(sky.moon_on(local_day(SOLAR_ECLIPSES[1] + dt.timedelta(days=4))))
        days = [dt.date(2027, 1, 1) + dt.timedelta(days=k) for k in range(365)]
        kinds = [sky.moon_on(d) for d in days]
        self.assertEqual(kinds.count("fullmoon"), 12)                # one a month, give or take a blue Moon
        self.assertIn(kinds.count("newmoon"), (12, 13))

    def test_a_moon_in_a_sentence(self):
        self.assertTrue(sky.moon_note(LUNAR_ECLIPSES[0]).startswith("Full Moon, 100% lit. It is full about now."))
        self.assertRegex(sky.moon_note(SOLAR_ECLIPSES[1]), r"^New Moon, 0% lit\. Full Moon in about 1[45] days\.$")
        self.assertIn("Full Moon tomorrow.", sky.moon_note(LUNAR_ECLIPSES[0] - dt.timedelta(days=1)))
        self.assertIn("It was full yesterday.", sky.moon_note(LUNAR_ECLIPSES[0] + dt.timedelta(days=1)))

    def test_the_moon_as_a_picture(self):
        r = mascot.MOON_R
        lit = lambda rows: sum(ch in "la" for row in rows for ch in row)  # noqa: E731
        full, new = mascot.moon_rows(180), mascot.moon_rows(0)
        self.assertEqual((len(full), {len(row) for row in full}), (2 * r + 1, {2 * r + 1}))
        self.assertNotIn("d", "".join(full))
        self.assertEqual(lit(new), 0)
        self.assertIn("a", "".join(full))                            # the seas show
        first, last = mascot.moon_rows(90), mascot.moon_rows(270)
        self.assertTrue(all(row[-1] in ".la" and row[0] in ".d" for row in first))    # lit on the right
        self.assertTrue(all(row[0] in ".la" and row[-1] in ".d" for row in last))     # lit on the left
        norm = lambda rows: [row.replace("a", "l") for row in rows]     # noqa: E731 (the seas stay put)
        self.assertEqual(norm(first), [row[::-1] for row in norm(last)])
        self.assertLess(lit(mascot.moon_rows(45)), lit(first))
        self.assertLess(lit(first), lit(mascot.moon_rows(135)))
        self.assertLess(lit(mascot.moon_rows(135)), lit(full))
        self.assertEqual(lit(mascot.moon_rows(60)), lit(mascot.moon_rows(300)))


class SeasonTest(unittest.TestCase):
    def test_the_sun_at_the_equinoxes_and_solstices(self):
        for when, lon, _ in SEASONS_2026:
            self.assertLess(gap(sky.sun_longitude(when), lon), 0.05, when)     # within about an hour

    def test_the_days(self):
        for when, _, name in SEASONS_2026:
            self.assertEqual(sky.season_on(local_day(when)), name, when)
            self.assertIsNone(sky.season_on(local_day(when) + dt.timedelta(days=2)), when)
        hits = [d for d in (dt.date(2027, 1, 1) + dt.timedelta(days=k) for k in range(365)) if sky.season_on(d)]
        self.assertEqual(len(hits), 4)


class PlanetTest(unittest.TestCase):
    def test_earth_is_opposite_the_sun(self):
        self.assertLess(gap(sky.heliocentric(at(2026, 3, 20, 14, 46))["Earth"], 180), 1)   # the March equinox
        for year in range(1990, 2045, 7):
            when = at(year, 5, 17, 6, 0)
            self.assertLess(gap(sky.heliocentric(when)["Earth"], sky.sun_longitude(when) + 180), 1, year)

    def test_oppositions_and_conjunctions(self):
        # opposition or inferior conjunction: in line with the Earth; superior conjunction: behind the Sun
        events = [("Jupiter", at(2026, 1, 10, 12), 0), ("Saturn", at(2026, 10, 4, 12), 0), ("Mars", at(2027, 2, 19, 12), 0),
                  ("Venus", at(2026, 10, 24, 12), 0), ("Venus", at(2026, 1, 6, 12), 180), ("Mars", at(2026, 1, 9, 12), 180)]
        for planet, when, apart in events:
            lon = sky.heliocentric(when)
            self.assertLess(abs(gap(lon[planet], lon["Earth"]) - apart), 2, (planet, when))

    def test_they_move_at_their_own_pace(self):
        a, b = sky.heliocentric(at(2026, 1, 1)), sky.heliocentric(at(2026, 1, 31))
        moved = {k: (b[k] - a[k]) % 360 for k in a}
        self.assertEqual(sorted(moved, key=moved.get, reverse=True), ["Mercury", "Venus", "Earth", "Mars", "Jupiter", "Saturn"])
        self.assertAlmostEqual(moved["Earth"], 29.6, delta=1)

    def test_the_orrery(self):
        when = at(2026, 12, 27, 12)
        rows = mascot.orrery_rows(when)
        w, h = mascot.ORRERY_SIZE
        self.assertEqual((len(rows), {len(r) for r in rows}), (h, {w}))
        pal = set(mascot.ART_PALETTE) | {"."}
        self.assertTrue(all(set(r) <= pal for r in rows))
        for letter in "SYivEzxBCNKO":
            self.assertIn(letter, "".join(rows), letter)
        lon, (cx, cy) = sky.heliocentric(when), (w // 2, h // 2)
        import math
        a = math.radians(lon["Earth"])
        self.assertEqual(rows[cy - round(10 * math.sin(a))][cx + round(10 * math.cos(a))], "z")    # the Earth, at r = 10
        self.assertEqual(rows[cy][cx], "Y")                                                       # the Sun in the middle
        self.assertNotEqual(rows, mascot.orrery_rows(at(2027, 6, 27, 12)))


class EggTest(unittest.TestCase):
    QUIET = dt.date(2027, 7, 5)          # no holiday, no Moon or season event in any time zone

    def test_the_order_of_the_days(self):
        self.assertEqual(mascot.fun_day(dt.date(2027, 4, 1)), "aprilfools")
        self.assertEqual(mascot.fun_day(dt.date(2027, 8, 13)), "friday13")       # before the Perseids
        self.assertEqual(mascot.fun_day(dt.date(2027, 8, 2)), "eclipse")          # a real eclipse first
        self.assertEqual(mascot.fun_day(local_day(SEASONS_2026[3][0])), "solstice_december")
        self.assertEqual(mascot.fun_day(local_day(SEASONS_2026[1][0])), "solstice_june")
        self.assertEqual(mascot.fun_day(local_day(LUNAR_ECLIPSES[0])), "fullmoon")
        self.assertIsNone(mascot.fun_day(self.QUIET))
        self.assertEqual(mascot.fun_day(self.QUIET, hour=3), "owl")
        self.assertIsNone(mascot.fun_day(self.QUIET, hour=5))
        self.assertIsNone(mascot.fun_day(self.QUIET, hour=0))
        self.assertEqual(mascot.fun_day(dt.date(2027, 4, 1), hour=3), "aprilfools")
        for day in ("aprilfools", "friday13", "equinox_march", "solstice_june", "equinox_september",
                    "solstice_december", "fullmoon", "newmoon", "owl"):
            self.assertTrue(mascot.FUN_LINES.get(day), day)

    def test_geocentric_day(self):
        april = dt.date(2027, 4, 1)
        for k in range(12):
            self.assertIn(mascot.fun_verb("think", 100.0, 100.0 + k * mascot.VERB_SECONDS, today=april), mascot.VERBS["geo"])
        self.assertIn(mascot.fun_verb("dance", 100.0, 100.0, today=april), mascot.VERBS["dance"])
        self.assertIn(mascot.fun_verb("think", 100.0, 100.0, today=self.QUIET), mascot.VERBS["think"])

    def test_the_logbook(self):
        ids = [k for k, _ in mascot.EGGS]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(name and name[0].isupper() for _, name in mascot.EGGS))
        r = Renderer(Look(width=90, color="truecolor"))
        plain = lambda s: re.sub(r"\x1b\[[0-9;]*m", "", s)  # noqa: E731
        book = plain(r.fun("eggs"))
        self.assertIn(f"0 of {len(ids)} found", book)
        self.assertEqual(book.count("???"), len(ids))
        self.assertIn("A comet!", plain(r.fun("comet")))
        self.assertIn("De revolutionibus", plain(r.fun("heliocentric")))
        self.assertIn("% lit", plain(r.fun("moon")))
        book = plain(r.fun("eggs"))
        self.assertIn(f"3 of {len(ids)} found", book)
        self.assertIn("A comet", book)
        self.assertIn("The orrery", book)
        self.assertEqual(book.count("???"), len(ids) - 3)

    def test_night_owl_and_black_cat_in_the_banner(self):
        r = Renderer(Look(width=100, color="truecolor"))
        owl = r.header("0.6.0", "m/X-4bit", "ask", "/tmp", None, day="owl")
        self.assertIn("139;107;79", owl)                            # the owl's brown
        self.assertIn("The seeing is best after midnight", owl)
        cat = r.header("0.6.0", "m/X-4bit", "ask", "/tmp", None, day="friday13")
        self.assertIn("156;255;87", cat)                            # the cat's green eyes
        plain = r.header("0.6.0", "m/X-4bit", "ask", "/tmp", None)
        self.assertNotIn("139;107;79", plain)
        self.assertNotIn("156;255;87", plain)
        self.assertTrue({"owl", "cat"} <= r.found)
        full = r.header("0.6.0", "m/X-4bit", "ask", "/tmp", None, day="fullmoon")
        self.assertIn("Full Moon", full)
        self.assertEqual(mascot.perch(["ab", "cd"], ["x"]), ["ab..", "cd.x"])

    def test_the_web_gets_the_same_sky(self):
        a = mascot.art()
        self.assertEqual(a["phases"], list(sky.PHASES))
        self.assertEqual([tuple(x) for x in a["seasons"]], [tuple(x) for x in sky.SEASONS])
        self.assertEqual(set(a["planets"]), set(sky.PLANETS))
        self.assertEqual(a["orrery"]["base"], mascot.ORRERY_BASE)
        self.assertEqual({k for k, _ in a["eggs"]}, {k for k, _ in mascot.EGGS})


if __name__ == "__main__":
    unittest.main()
