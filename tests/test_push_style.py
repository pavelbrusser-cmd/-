import unittest
from urllib.parse import parse_qs

from calendar_digest.push_automation import notification_text
from calendar_digest.push_style import notification_title
from calendar_digest.push_transport import _payload
from test_push_transport import SETTINGS, decrypted


class PushStyleTests(unittest.TestCase):
    def test_three_distinct_markers_with_text_and_no_priority_changes(self):
        titles = [notification_title(category, label) for category, label in (
            ("birthdays", "День рождения"), ("google_events", "Событие Google"),
            ("optimization", "Рекомендации по графику"))]
        self.assertEqual([title.split()[0] for title in titles], ["🟡", "🔵", "🟣"])
        for title in titles:
            body = _payload(SETTINGS, title=title, message="Тест", url=None)
            parameters = parse_qs(body.decode())
            self.assertEqual(parameters["encrypted"], ["1"])
            self.assertEqual(parameters["priority"], ["0"])
            self.assertNotIn("html", parameters)
            self.assertNotIn("sound", parameters)
            self.assertEqual(decrypted(parameters["title"][0]), title)
            self.assertNotIn(title, body.decode())

    def test_all_reminder_categories_keep_original_timing_and_plain_body(self):
        for category, marker in (("birthdays", "🟡"), ("control", "🔵"), ("periodic_control", "🔵"), ("google_events", "🔵")):
            title, message = notification_text(dict(category=category, rule="d1", all_day=True,
                event_start="2026-12-03", title="Пример", calendar_name="Календарь"))
            self.assertTrue(title.startswith(marker + " "))
            self.assertTrue(title.endswith("за 1 день"))
            self.assertIn("03.12.2026", message)

    def test_test_label_keeps_marker_first(self):
        self.assertEqual(notification_title("optimization", "Рекомендации", test=True), "🟣 [Проверка] Рекомендации")
