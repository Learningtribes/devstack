"""VEDA replay LMS seeds (Studio video uploads gate)."""
import unittest

from veda import video_uploads_enabled_seed


class VedaSeedScriptTests(unittest.TestCase):
    def test_video_uploads_seed_sets_global_flags(self):
        body = video_uploads_enabled_seed()
        self.assertIn('VideoUploadsEnabledByDefault', body)
        self.assertIn('enabled_for_all_courses', body)
        self.assertIn('VideoUploadsEnabledByDefault.current()', body)
        self.assertIn('enabled=True', body)
        self.assertNotIn('update_or_create', body)


if __name__ == '__main__':
    unittest.main()