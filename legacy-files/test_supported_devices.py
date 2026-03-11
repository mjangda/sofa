"""Tests for the SupportedDevices bug fix in build-sofa-feed.py.

Validates that:
1. fetch_latest_os_version_info picks the most recent version by date,
   not the one with the most devices.
2. layer_supported_devices preserves explicit device lists and only
   fills in versions with empty lists.
3. update_supported_devices_in_feed does not overwrite explicit GDMF
   device lists with accumulated/merged data.
"""

import importlib.util
import sys
import os
import types
import unittest

# Stub out third-party and local modules so we can import build-sofa-feed.py
# without installing its full dependency tree.
for mod_name in [
    "certifi", "requests", "bs4", "bs4.NavigableString",
    "feedgen", "feedgen.feed", "lxml", "packaging", "packaging.version",
    "process_ipsw", "process_uma",
]:
    if mod_name not in sys.modules:
        sys.modules[mod_name] = types.ModuleType(mod_name)

# feedgen.feed needs a FeedGenerator attr
sys.modules["feedgen.feed"].FeedGenerator = type("FeedGenerator", (), {})
# bs4 needs BeautifulSoup and NavigableString
sys.modules["bs4"].BeautifulSoup = type("BeautifulSoup", (), {})
sys.modules["bs4"].NavigableString = type("NavigableString", (), {})
# packaging.version needs parse — also attach as attr on packaging
_pkg_version = sys.modules["packaging.version"]
_pkg_version.parse = lambda v: tuple(int(x) for x in v.split("."))
sys.modules["packaging"].version = _pkg_version

# Import build-sofa-feed.py as a module (filename has hyphens)
spec = importlib.util.spec_from_file_location(
    "build_sofa_feed",
    os.path.join(os.path.dirname(__file__), "build-sofa-feed.py"),
)
bsf = importlib.util.module_from_spec(spec)
sys.modules["build_sofa_feed"] = bsf
spec.loader.exec_module(bsf)


class TestFetchLatestOsVersionInfo(unittest.TestCase):
    """fetch_latest_os_version_info should pick by date first, not device count."""

    def _make_gdmf(self, versions):
        return {"PublicAssetSets": {"macOS": versions}}

    def test_picks_latest_date_over_more_devices(self):
        gdmf = self._make_gdmf([
            {
                "ProductVersion": "15.1",
                "Build": "A",
                "PostingDate": "2025-01-01",
                "SupportedDevices": ["Mac1", "Mac2", "Mac3", "Mac4"],
            },
            {
                "ProductVersion": "15.1",
                "Build": "B",
                "PostingDate": "2025-02-01",
                "SupportedDevices": ["Mac1", "Mac2"],
            },
        ])
        result = bsf.fetch_latest_os_version_info("macOS", "15", gdmf)
        # Should pick Build B (later date) even though it has fewer devices
        self.assertEqual(result["Build"], "B")
        self.assertEqual(result["SupportedDevices"], ["Mac1", "Mac2"])

    def test_uses_device_count_as_tiebreaker_for_same_date(self):
        gdmf = self._make_gdmf([
            {
                "ProductVersion": "15.1",
                "Build": "A",
                "PostingDate": "2025-02-01",
                "SupportedDevices": ["Mac1"],
            },
            {
                "ProductVersion": "15.1",
                "Build": "B",
                "PostingDate": "2025-02-01",
                "SupportedDevices": ["Mac1", "Mac2", "Mac3"],
            },
        ])
        result = bsf.fetch_latest_os_version_info("macOS", "15", gdmf)
        # Same date — should pick B (more devices as tiebreaker)
        self.assertEqual(result["Build"], "B")

    def test_returns_empty_when_no_match(self):
        gdmf = self._make_gdmf([
            {
                "ProductVersion": "14.5",
                "Build": "A",
                "PostingDate": "2025-01-01",
                "SupportedDevices": ["Mac1"],
            },
        ])
        result = bsf.fetch_latest_os_version_info("macOS", "15", gdmf)
        self.assertEqual(result, {})


class TestLayerSupportedDevices(unittest.TestCase):
    """layer_supported_devices should only fill in empty device lists."""

    def test_preserves_explicit_devices(self):
        versions = [
            {"15.0": ["Mac1", "Mac2"]},
            {"15.1": ["Mac3"]},
        ]
        result = bsf.layer_supported_devices(versions)
        # Both should keep their original explicit lists
        self.assertEqual(result[0]["15.0"], ["Mac1", "Mac2"])
        self.assertEqual(result[1]["15.1"], ["Mac3"])

    def test_fills_empty_with_cumulative(self):
        versions = [
            {"15.0": ["Mac1", "Mac2"]},
            {"15.1": []},
        ]
        result = bsf.layer_supported_devices(versions)
        # 15.0 untouched, 15.1 gets fallback from 15.0
        self.assertEqual(result[0]["15.0"], ["Mac1", "Mac2"])
        self.assertEqual(result[1]["15.1"], ["Mac1", "Mac2"])

    def test_cumulative_grows_across_versions(self):
        versions = [
            {"15.0": ["Mac1"]},
            {"15.1": ["Mac2"]},
            {"15.2": []},
        ]
        result = bsf.layer_supported_devices(versions)
        # 15.2 has no explicit devices, should get cumulative of Mac1 + Mac2
        self.assertEqual(result[0]["15.0"], ["Mac1"])
        self.assertEqual(result[1]["15.1"], ["Mac2"])
        self.assertEqual(sorted(result[2]["15.2"]), ["Mac1", "Mac2"])

    def test_does_not_backfill_earlier_versions(self):
        versions = [
            {"15.0": ["Mac1"]},
            {"15.1": ["Mac1", "Mac2", "Mac3"]},
        ]
        result = bsf.layer_supported_devices(versions)
        # 15.0 should NOT gain Mac2/Mac3 from 15.1
        self.assertEqual(result[0]["15.0"], ["Mac1"])

    def test_separate_major_versions(self):
        versions = [
            {"14.0": ["OldMac1"]},
            {"15.0": []},
        ]
        result = bsf.layer_supported_devices(versions)
        # 15.0 is a different major version — should NOT inherit from 14.x
        self.assertEqual(result[0]["14.0"], ["OldMac1"])
        self.assertEqual(result[1]["15.0"], [])


class TestUpdateSupportedDevicesInFeed(unittest.TestCase):
    """The final consolidation in update_supported_devices_in_feed should
    not overwrite explicit GDMF device lists."""

    def _make_feed(self, releases):
        """Build a minimal feed structure with the given security releases."""
        return {
            "OSVersions": [
                {
                    "Latest": releases[0],
                    "SecurityReleases": releases,
                }
            ]
        }

    def test_explicit_devices_preserved(self):
        releases = [
            {
                "ProductVersion": "15.0",
                "SupportedDevices": ["Mac1", "Mac2"],
            },
            {
                "ProductVersion": "15.1",
                "SupportedDevices": ["Mac3"],
            },
        ]
        feed = self._make_feed(releases)
        supported_devices_data = {}
        result = bsf.update_supported_devices_in_feed(feed, supported_devices_data)

        # Find releases in result
        all_releases = []
        for ov in result["OSVersions"]:
            for rt in ["Latest", "SecurityReleases"]:
                r = ov.get(rt)
                if r:
                    all_releases.extend(r if isinstance(r, list) else [r])

        by_version = {r["ProductVersion"]: r["SupportedDevices"] for r in all_releases}
        # Explicit lists should be kept, not merged
        self.assertEqual(by_version["15.0"], ["Mac1", "Mac2"])
        self.assertEqual(by_version["15.1"], ["Mac3"])

    def test_empty_devices_get_fallback(self):
        releases = [
            {
                "ProductVersion": "15.0",
                "SupportedDevices": ["Mac1", "Mac2"],
            },
            {
                "ProductVersion": "15.1",
                "SupportedDevices": [],
            },
        ]
        feed = self._make_feed(releases)
        supported_devices_data = {}
        result = bsf.update_supported_devices_in_feed(feed, supported_devices_data)

        all_releases = []
        for ov in result["OSVersions"]:
            for rt in ["Latest", "SecurityReleases"]:
                r = ov.get(rt)
                if r:
                    all_releases.extend(r if isinstance(r, list) else [r])

        by_version = {r["ProductVersion"]: r["SupportedDevices"] for r in all_releases}
        self.assertEqual(by_version["15.0"], ["Mac1", "Mac2"])
        # 15.1 had no devices — should get fallback from cumulative
        self.assertIn("Mac1", by_version["15.1"])


class TestRealWorldScenario(unittest.TestCase):
    """Reproduce the exact bug: 26.3.2 has only J700AP in GDMF but SOFA
    inflates it with all 62+ devices from 26.3.1."""

    MANY_DEVICES = [
        "J152FAP", "J160AP", "J180dAP", "J185AP", "J185FAP",
        "J214KAP", "J215AP", "J274AP", "J293AP", "J313AP",
        "J314cAP", "J314sAP", "J316cAP", "J316sAP",
        "J375cAP", "J375dAP", "J413AP", "J414cAP", "J414sAP",
        "J415AP", "J416cAP", "J416sAP", "J433AP", "J434AP",
        "J456AP", "J457AP", "J473AP", "J474sAP", "J475cAP",
        "J475dAP", "J493AP", "J504AP",
        "VMA2MACOSAP", "VMM-x86_64",
    ]

    def _make_gdmf(self):
        """Mirror Apple's GDMF: two entries for 26.3.1, one for 26.3.2."""
        return {
            "PublicAssetSets": {
                "macOS": [
                    {
                        "ProductVersion": "26.3.1",
                        "Build": "25D2128",
                        "PostingDate": "2026-03-04",
                        "ExpirationDate": "2026-06-09",
                        "SupportedDevices": self.MANY_DEVICES.copy(),
                    },
                    {
                        "ProductVersion": "26.3.1",
                        "Build": "25D2128",
                        "PostingDate": "2026-03-04",
                        "ExpirationDate": "2026-06-08",
                        "SupportedDevices": ["J700AP"],
                    },
                    {
                        "ProductVersion": "26.3.2",
                        "Build": "25D2140",
                        "PostingDate": "2026-03-10",
                        "ExpirationDate": "2026-06-09",
                        "SupportedDevices": ["J700AP"],
                    },
                    {
                        "ProductVersion": "26.3",
                        "Build": "25D100",
                        "PostingDate": "2026-02-11",
                        "ExpirationDate": "2026-06-09",
                        "SupportedDevices": self.MANY_DEVICES.copy(),
                    },
                ]
            }
        }

    def test_fetch_latest_picks_correct_entry_for_26_3_2(self):
        """26.3.2 has one GDMF entry with J700AP — should return just that."""
        gdmf = self._make_gdmf()
        result = bsf.fetch_latest_os_version_info("macOS", "26.3.2", gdmf)
        self.assertEqual(result["SupportedDevices"], ["J700AP"])
        self.assertEqual(result["ProductVersion"], "26.3.2")

    def test_fetch_latest_picks_larger_list_for_26_3_1(self):
        """26.3.1 has two GDMF entries with same date — should pick the
        one with more devices (tiebreaker)."""
        gdmf = self._make_gdmf()
        result = bsf.fetch_latest_os_version_info("macOS", "26.3.1", gdmf)
        self.assertEqual(result["SupportedDevices"], self.MANY_DEVICES)

    def test_update_feed_preserves_26_3_2_single_device(self):
        """Full pipeline: 26.3.2 should keep only J700AP, not inherit
        the 62-device list from 26.3.1."""
        releases_26_3 = {
            "ProductVersion": "26.3",
            "SupportedDevices": self.MANY_DEVICES.copy(),
        }
        releases_26_3_1 = {
            "ProductVersion": "26.3.1",
            "SupportedDevices": self.MANY_DEVICES.copy(),
        }
        releases_26_3_2 = {
            "ProductVersion": "26.3.2",
            "SupportedDevices": ["J700AP"],
        }
        feed = {
            "OSVersions": [
                {
                    "Latest": releases_26_3_2,
                    "SecurityReleases": [
                        releases_26_3_2,
                        releases_26_3_1,
                        releases_26_3,
                    ],
                }
            ]
        }
        result = bsf.update_supported_devices_in_feed(feed, {})

        all_releases = []
        for ov in result["OSVersions"]:
            for rt in ["Latest", "SecurityReleases"]:
                r = ov.get(rt)
                if r:
                    all_releases.extend(r if isinstance(r, list) else [r])

        by_version = {r["ProductVersion"]: r["SupportedDevices"] for r in all_releases}

        # 26.3.2 MUST only have J700AP — this is the core bug assertion
        self.assertEqual(by_version["26.3.2"], ["J700AP"])
        # 26.3.1 and 26.3 should keep their full lists
        self.assertEqual(sorted(by_version["26.3.1"]), sorted(self.MANY_DEVICES))
        self.assertEqual(sorted(by_version["26.3"]), sorted(self.MANY_DEVICES))


if __name__ == "__main__":
    unittest.main()
