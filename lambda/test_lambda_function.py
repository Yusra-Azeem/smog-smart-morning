import importlib.util
import math
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("lambda_function.py")
SPEC = importlib.util.spec_from_file_location("smog_lambda", MODULE_PATH)
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


def station(name, lon, value=100, minutes_ago=10, lat=0):
    return {
        "name": name,
        "lat": lat,
        "lon": lon,
        "pm25": value,
        "minutes_ago": minutes_ago,
    }


def route(length_km=15, duration_seconds=3600):
    # At the equator, 0.135 degrees longitude is approximately 15 km.
    return {
        "id": 7,
        "coordinates": [[0, 0], [length_km / 111.2, 0]],
        "distance_km": length_km,
        "duration_seconds": duration_seconds,
    }


class RouteCoverageTests(unittest.TestCase):
    def test_clustered_stations_do_not_cover_long_route(self):
        result = app.summarize_route(
            route(), [station("A", 0.01), station("B", 0.02)]
        )
        self.assertFalse(result["data_sufficient"])
        self.assertEqual(result["monitored_section_count"], 1)
        self.assertEqual(result["required_section_count"], 2)
        self.assertIsNone(result["exposure_index"])

    def test_stations_spread_across_sections_allow_comparison(self):
        result = app.summarize_route(route(duration_seconds=7200), [
            station("A", 0.018, 90),
            station("B", 0.063, 120),
            station("C", 0.108, 150),
        ])
        self.assertTrue(result["data_sufficient"])
        self.assertEqual(result["monitored_section_count"], 3)
        self.assertEqual(result["average_pm25"], 120)
        self.assertEqual(result["exposure_index"], 240)

    def test_short_route_needs_two_fresh_readings_in_one_section(self):
        short = route(length_km=4)
        short["coordinates"] = [[0, 0], [4 / 111.2, 0]]
        result = app.summarize_route(short, [station("A", 0.01), station("B", 0.02)])
        self.assertTrue(result["data_sufficient"])
        self.assertEqual(result["required_section_count"], 1)

    def test_stale_station_does_not_count_toward_coverage(self):
        result = app.summarize_route(route(), [
            station("fresh", 0.018, 90),
            station("stale", 0.063, 200, minutes_ago=181),
            station("fresh2", 0.02, 110),
        ])
        self.assertFalse(result["data_sufficient"])
        self.assertEqual(result["fresh_station_count"], 2)
        self.assertEqual(result["monitored_section_count"], 1)
        stale_row = next(row for row in result["nearby_stations"] if row["name"] == "stale")
        self.assertTrue(stale_row["stale"])
        self.assertIsNone(stale_row["pm25"])

    def test_sample_stations_are_display_only(self):
        result = app.summarize_route(
            route(), [station("sample", 0.018), station("sample2", 0.063), station("sample3", 0.108)],
            use_for_recommendation=False,
        )
        self.assertFalse(result["data_sufficient"])
        self.assertEqual(result["fresh_station_count"], 0)
        self.assertIsNone(result["average_pm25"])
        self.assertIsNone(result["exposure_index"])
        self.assertTrue(all(row["status"] == "sample" for row in result["nearby_stations"]))


class RouteDurationTests(unittest.TestCase):
    def test_route_uses_summary_overview_duration(self):
        class Places:
            def geocode(self, **kwargs):
                return {"ResultItems": [{"Position": [0, 0], "Title": "Place"}]}

        class Routes:
            def calculate_routes(self, **kwargs):
                return {"Routes": [{
                    "Summary": {"Overview": {"Duration": 7200}},
                    "Legs": [{"TravelDuration": 0, "Geometry": {"LineString": [[0, 0], [0.03, 0]]}}],
                }]}

        with patch.object(app, "get_location_clients", return_value=(Places(), Routes())), \
             patch.object(app, "fetch_live_stations", return_value=[]):
            response = app.source_to_destination("A", "B")
        self.assertEqual(response["routes"][0]["duration_seconds"], 7200)
        self.assertEqual(response["source"], "sample")
        self.assertFalse(response["recommendation_available"])
        self.assertIsNone(response["routes"][0]["exposure_index"])

    def test_nonfinite_or_negative_summary_duration_is_rejected(self):
        for value in (math.inf, -1):
            class Places:
                def geocode(self, **kwargs):
                    return {"ResultItems": [{"Position": [0, 0], "Title": "Place"}]}

            class Routes:
                def calculate_routes(self, **kwargs):
                    return {"Routes": [{
                        "Summary": {"Overview": {"Duration": value}},
                        "Legs": [{"Geometry": {"LineString": [[0, 0], [0.03, 0]]}}],
                    }]}

            with patch.object(app, "get_location_clients", return_value=(Places(), Routes())):
                with self.assertRaises(ValueError):
                    app.source_to_destination("A", "B")


if __name__ == "__main__":
    unittest.main()
