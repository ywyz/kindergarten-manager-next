"""Nextcloud backup target: independent endpoint/credentials, same protections.

Pure synthetic: the store layout and the URL validator only.  No DPAPI call,
no real endpoint, no network.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import webdav_credentials as wc


class NextcloudTargetTests(unittest.TestCase):
    def test_independent_storage_from_a_generic_webdav_target(self):
        generic = wc.WebdavCredentialStore("C:/synthetic/cred")
        nextcloud = wc.NextcloudCredentialStore("C:/synthetic/cred")
        self.assertNotEqual(generic.store_dir, nextcloud.store_dir)
        self.assertNotEqual(generic.config_path, nextcloud.config_path)
        self.assertEqual(nextcloud.store_dir.name, wc.NEXTCLOUD_STORE_DIR_NAME)
        self.assertEqual(
            nextcloud.config_path.name, wc.NEXTCLOUD_CONFIG_FILE_NAME
        )
        # Both live strictly inside the same credential root.
        root = Path("C:/synthetic/cred")
        self.assertEqual(nextcloud.config_path.parent.parent, root)
        self.assertEqual(generic.config_path.parent.parent, root)

    def test_nextcloud_keeps_its_own_dpapi_description(self):
        self.assertNotEqual(
            wc.NextcloudCredentialStore.dpapi_description,
            wc.WebdavCredentialStore.dpapi_description,
        )

    def test_nextcloud_webdav_root_url_is_accepted(self):
        url = wc.normalize_collection_url(
            "https://cloud.example.test/remote.php/dav/files/teacher/"
        )
        self.assertEqual(
            url, "https://cloud.example.test/remote.php/dav/files/teacher/"
        )

    def test_nextcloud_url_must_stay_https_and_path_safe(self):
        for bad in (
            "http://cloud.example.test/remote.php/dav/files/teacher/",
            "https://cloud.example.test/remote.php/dav/files/../../etc/",
            "https://cloud.example.test/remote.php/dav/files/%2e%2e/",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(wc.WebdavCredentialError):
                    wc.normalize_collection_url(bad)


if __name__ == "__main__":
    unittest.main()
