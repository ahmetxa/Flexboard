import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import adb_probe_group_b as probe


class TestAdbProbeGroupB(unittest.TestCase):
    def test_parse_devices_output(self):
        sample = (
            "List of devices attached\n"
            "* daemon started successfully\n"
            "ABC123\tdevice product:husky model:Pixel_8_Pro device:husky\n"
            "DEF456\tunauthorized\n"
        )
        devices = probe.parse_devices_output(sample)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0]["serial"], "ABC123")
        self.assertEqual(devices[0]["state"], "device")
        self.assertEqual(devices[0]["model"], "Pixel_8_Pro")
        self.assertEqual(devices[1]["state"], "unauthorized")

    def test_parse_package_dump_installed_and_threshold(self):
        dump = (
            "Packages:\n"
            "  Package [com.google.android.aicore] (12345):\n"
            "    userId=10123\n"
            "    versionCode=310000 minSdk=34 targetSdk=35\n"
            "    versionName=0.release.12345\n"
            "    User 0: ceDataInode=1 installed=true hidden=false enabled=0\n"
        )
        info = probe.parse_package_dump("com.google.android.aicore", dump, min_version_code=296390)
        self.assertTrue(info["installed"])
        self.assertEqual(info["version_code"], 310000)
        self.assertEqual(info["version_name"], "0.release.12345")
        self.assertFalse(info["is_stub"])
        self.assertTrue(info["meets_min_version"])

    def test_parse_package_dump_below_threshold_and_stub(self):
        dump_low = "versionCode=200000 minSdk=34\nversionName=1.0\n"
        info_low = probe.parse_package_dump("com.google.android.aicore", dump_low, min_version_code=296390)
        self.assertTrue(info_low["installed"])
        self.assertFalse(info_low["meets_min_version"])

        dump_stub = "versionCode=100\nversionName=1.0-stub\n"
        info_stub = probe.parse_package_dump(
            "com.google.android.apps.pixel.creativeassistant",
            dump_stub,
        )
        self.assertTrue(info_stub["installed"])
        self.assertTrue(info_stub["is_stub"])

    def test_parse_package_dump_missing(self):
        info = probe.parse_package_dump(
            "com.google.android.apps.pixel.customizationbundle",
            "Unable to find package: com.google.android.apps.pixel.customizationbundle\n",
        )
        self.assertFalse(info["installed"])
        self.assertIsNone(info["version_code"])

    def test_parse_features(self):
        raw = (
            "feature:android.hardware.wifi\n"
            "feature:com.google.android.feature.PIXEL_2024_EXPERIENCE\n"
            "feature:com.google.android.feature.PIXEL_2025_EXPERIENCE=1\n"
        )
        parsed = probe.parse_features(raw)
        self.assertTrue(parsed["targets"]["com.google.android.feature.PIXEL_2024_EXPERIENCE"])
        self.assertTrue(parsed["targets"]["com.google.android.feature.PIXEL_2025_EXPERIENCE"])
        self.assertEqual(
            parsed["matched"],
            [
                "com.google.android.feature.PIXEL_2024_EXPERIENCE",
                "com.google.android.feature.PIXEL_2025_EXPERIENCE",
            ],
        )


if __name__ == "__main__":
    unittest.main()
