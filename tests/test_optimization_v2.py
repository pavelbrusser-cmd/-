"""Owner rules, scenario arithmetic and external privacy boundaries."""

from dataclasses import replace
from datetime import datetime
import json
import unittest

from calendar_digest.optimization import analyze, render, MOSCOW, Policy
from calendar_digest.optimization_classification import classify, WORK_CALENDAR, CONTROL_CALENDAR
from calendar_digest.optimization_statistics import event_id
from calendar_digest.optimization_working_copy import render_working
from calendar_digest.optimization_selection import metadata, enrich, select_week
from test_optimization import meeting
from test_selection import resource, event as ical_event

NOW = datetime(2026, 12, 3, 19, tzinfo=MOSCOW)
OWNER = ("pavel.brusser@gazprombank.ru", "")
OTHER = ("svetlana.lyapina@gazprombank.ru", "")


def work(uid="a", day=4, start="10:00", end="11:00", **kwargs):
    args = dict(source_id="mailru_1", account_email="infrastructure.gpb@mail.ru", calendar_id=WORK_CALENDAR,
                calendar_name="График", start=f"2026-12-{day:02d}T{start}:00+03:00", end=f"2026-12-{day:02d}T{end}:00+03:00")
    args.update(kwargs)
    return meeting(uid, **args)


def control(title, **kwargs):
    args = dict(title=title, source_id="mailru_2", calendar_id=CONTROL_CALENDAR, calendar_name="Контроль поручений",
                account_email="gpb.control@mail.ru", attendees=(OWNER, OTHER))
    args.update(kwargs)
    return work("task", **args)


class ClassificationTests(unittest.TestCase):
    def test_owner_attendance_for_sync_does_not_make_other_assignment_personal(self):
        task = control("СЛ. Представить результат")
        self.assertEqual(classify(task).responsibility, "other")
        report = analyze([work(), task], now=NOW)
        self.assertTrue(report["complete"])
        self.assertEqual(report["conflict_count"], 0)
        self.assertEqual(report["statistics"]["before"]["total"]["meeting_minutes"], 60)
        self.assertEqual(report["days"][0]["work_busy_minutes"], 60)

    def test_owner_control_keeps_responsibility_without_booking_time(self):
        task = control("Подготовить результат")
        self.assertEqual(classify(task).responsibility, "owner")
        report = analyze([work(priority=1), task], now=NOW)
        self.assertEqual(report["conflict_count"], 0)
        self.assertEqual(report["statistics"]["before"]["total"]["meeting_minutes"], 60)
        self.assertEqual(report["statistics"]["net_minutes"], 0)
        self.assertEqual(report["statistics"]["coverage"]["residual_risks"], 0)

    def test_secretaries_both_addresses_are_not_owner(self):
        for addr in ("pab@gazprombank.ru", "pabs@gazprombank.ru"):
            self.assertEqual(classify(control("Подготовить результат", attendees=((addr, ""),))).responsibility, "unknown")
            task = control("Подготовить результат", description="Исполнитель: " + addr, attendees=(OWNER, (addr, "")))
            self.assertEqual(classify(task).responsibility, "other")

    def test_two_executors_and_compact_prefix(self):
        task = control("СЛ, ВМ.Представить результат", attendees=(OWNER, OTHER, ("murashovva@gpbih.ru", "")))
        self.assertEqual(classify(task).responsibility, "other")
        self.assertEqual(len(classify(task).executors), 2)

    def test_calendar_reminder_separator_alert_prefix_and_digraphs(self):
        self.assertEqual(classify(control("Напоминание_Конференция")).kind,"reminder")
        event=control("!!!СШ. Результат", attendees=(OWNER,("svetlana.shelenina@gazprombank.ru","")))
        self.assertEqual(classify(event).responsibility,"other")
        self.assertEqual(classify(control("!!!ХХ. Результат")).responsibility,"unknown")

    def test_ambiguous_names_and_conflicting_description_fail_closed(self):
        task = control("СЛ. Результат", attendees=(OWNER, OTHER, ("sergey.lukin@example.test", "")))
        self.assertEqual(classify(task).responsibility, "unknown")
        task = control("СЛ. Результат", description="Исполнитель: pavel.brusser@gazprombank.ru")
        self.assertEqual(classify(task).responsibility, "unknown")
        report = analyze([task], now=NOW)
        self.assertTrue(report["complete"])
        self.assertTrue(report["days"][0]["windows"])
        self.assertTrue(report["days"][3]["windows"])

    def test_missing_initials_is_not_owner_rule_for_meetings_or_reminders(self):
        self.assertEqual(classify(work(title="Обсуждение бюджета", attendees=(OWNER,))).kind, "meeting")
        reminder = work(title="Напоминание: позвонить", attendees=(OWNER,))
        self.assertEqual(classify(reminder).kind, "reminder")
        report = analyze([reminder], now=NOW)
        self.assertEqual(report["days"][0]["work_busy_minutes"], 0)

    def test_all_icloud_types_remain_private_and_unknown_is_not_free(self):
        for label in ("meeting", "reminder", "control", "personal", "information"):
            event = work(source_id="icloud", analysis_categories=(label,), attendees=(OWNER,))
            self.assertTrue(classify(event).private)
            self.assertEqual(classify(event).kind, label)
        unknown = work(title="Неопределённая запись", source_id="google", account_email="pavel.brusser@gmail.com")
        report = analyze([unknown], now=NOW)
        self.assertFalse(report["complete"])
        self.assertEqual(report["statistics"]["meeting_minutes"], 0)
        self.assertFalse(report["statistics"]["availability_complete"])

    def test_control_deadline_is_not_a_day_of_work(self):
        task = replace(control("Подготовить результат"), start="2026-12-04", end="2026-12-05", all_day=True)
        report = analyze([task], now=NOW)
        self.assertTrue(report["complete"])
        self.assertEqual(report["days"][0]["work_busy_minutes"], 0)
        self.assertEqual(report["days"][0]["windows"][0]["minutes"], 600)

    def test_private_copy_does_not_erase_public_meeting_from_statistics(self):
        public = work()
        personal = replace(public, source_id="icloud", account_email="brusser@mail.ru")
        for events in ([personal, public], [public, personal]):
            report = analyze(events, now=NOW)
            self.assertEqual(report["statistics"]["before"]["total"]["meeting_minutes"], 60)
            self.assertEqual(report["conflict_count"], 0)


class ScenarioTests(unittest.TestCase):
    def sample(self):
        slots = {4:[("09:00","10:30"),("10:30","11:30"),("12:00","13:00"),("15:00","16:30")],
                 7:[("09:00","10:30"),("15:00","16:30")],
                 8:[("09:00","10:00"),("11:00","12:30"),("15:00","16:30")],
                 9:[("09:00","10:00"),("11:00","12:00"),("15:00","16:00")],
                 10:[("09:00","10:00"),("14:00","15:00")]}
        events = [work(f"{day}-{i}",day,start,end) for day, pairs in slots.items() for i,(start,end) in enumerate(pairs)]
        events.append(work("private",10,"16:00","17:00",source_id="icloud", analysis_categories=("personal",)))
        actions = []
        for uid, kind, day, begin, end in [("4-0","shorten",4,"09:00","10:00"),("4-2","move",7,"12:00","13:00"),
                                           ("8-0","replace",8,"09:00","09:20"),("9-0","shorten",9,"09:00","09:45")]:
            e = next(e for e in events if e.uid==uid)
            actions.append(dict(event_id=event_id(e),kind=kind,preparation_minutes=0,start=f"2026-12-{day:02d}T{begin}:00+03:00",end=f"2026-12-{day:02d}T{end}:00+03:00"))
        return events, actions

    def test_meeting_shortening_buffers_and_move_redistribution_are_distinct(self):
        events, actions = self.sample()
        report = analyze(events,now=NOW,scenario_actions=actions,policy=Policy(minimum_minutes=60))
        stats = report["statistics"]
        self.assertTrue(stats["complete"],stats["issues"])
        self.assertEqual((stats["meeting_minutes"],stats["net_minutes"]),(105,55))
        self.assertEqual([d["net_minutes"] for d in stats["days"]],[0,0,0,0,40,15,0])
        self.assertEqual(stats["before"]["total"]["window_minutes"],1485)
        self.assertEqual(stats["after"]["total"]["window_minutes"],1555)
        self.assertEqual(stats["moved_minutes"],60)
        self.assertEqual(stats["after"]["total"]["short_breaks"],0)
        self.assertEqual((stats["accepted"],stats["observed"]),(None,None))
        self.assertEqual(len(stats["days"]),7)
        body,html,push=render(report)
        self.assertIn("+55 мин",body);self.assertIn("+55 мин",html)
        self.assertLessEqual(len(push),1024)
        self.assertTrue(push.endswith("Прогноз, не фактическая экономия."))
        self.assertGreater(body.index("3. Статистика"),body.index("2. Что изменить"))

    def test_transfer_between_days_zero_and_evening_not_savings(self):
        event=work()
        for day,hour in ((7,"10"),(4,"20")):
            action=dict(event_id=event_id(event),kind="move",start=f"2026-12-{day:02d}T{hour}:00:00+03:00",
                        end=f"2026-12-{day:02d}T{int(hour)+1}:00:00+03:00")
            stats=analyze([event],now=NOW,scenario_actions=[action])["statistics"]
            self.assertEqual(stats["net_minutes"],0)
            self.assertEqual(stats["work_net_minutes"],0)
            if day==7:self.assertEqual(stats["redistribution"][0]["availability_delta"],90)

    def test_export_is_not_credited_unknown_replacement_and_alternatives(self):
        event=work()
        for actions in ([dict(event_id=event_id(event),kind="move",start="2026-12-11T10:00:00+03:00",end="2026-12-11T11:00:00+03:00")],
                        [dict(event_id=event_id(event),kind="cancel")],
                        [dict(event_id=event_id(event),kind="cancel",replacement_required=False)]*2):
            stats=analyze([event],now=NOW,scenario_actions=actions)["statistics"]
            self.assertFalse(stats["complete"]);self.assertIsNone(stats["net_minutes"])

    def test_overlapping_minutes_count_once(self):
        a=work();b=work("b",start="10:30",end="11:30")
        action=dict(event_id=event_id(a),kind="cancel",replacement_required=False)
        stats=analyze([a,b],now=NOW,scenario_actions=[action])["statistics"]
        self.assertEqual(stats["before"]["total"]["meeting_minutes"],90)
        self.assertEqual(stats["meeting_minutes"],30)

    def test_no_fake_gain_from_reclassifying_other_tasks_or_icloud(self):
        events=[work(),control("СЛ. Результат"),work("private",source_id="icloud",start="13:00",end="14:00")]
        stats=analyze(events,now=NOW)["statistics"]
        self.assertEqual(stats["before"]["total"]["meeting_minutes"],60)
        self.assertEqual(stats["net_minutes"],0)
        labelled = work("old-task", start="13:00",end="14:00",analysis_categories=("personal","scenario-replacement"))
        stats = analyze([work(), labelled], now=NOW)["statistics"]
        self.assertEqual(stats["before"]["total"]["net_minutes"],60)

    def test_incomplete_sources_allow_only_scoped_changes_and_no_free_time(self):
        a=work(); b=work("b",start="10:30",end="11:30")
        report=analyze([a,b],now=NOW,complete=False)
        self.assertEqual(report["statistics"]["before"]["total"]["meeting_minutes"],90)
        self.assertIsNone(report["statistics"]["net_minutes"])
        self.assertTrue(all(a["kind"]!="move" for a in report["statistics"]["actions"]))
        self.assertTrue(all(not d["windows"] for d in report["statistics"]["days"]))
        self.assertIn("Полный итог не определён",render(report)[2])

    def test_actual_proposer_uses_stated_durations_and_moves_conflicts(self):
        e=work(description="Можно сократить встречу до 30 мин без дополнительной подготовки")
        self.assertEqual(analyze([e],now=NOW)["statistics"]["net_minutes"],30)
        e=work(description="Можно заменить встречу письменным результатом за 20 мин")
        self.assertEqual(analyze([e],now=NOW)["statistics"]["net_minutes"],40)
        # Explicitly rule out shortening so this case tests relocation alone.
        report=analyze([work(description="Не сокращать"),work("b",start="10:30",end="11:30",description="Не сокращать")],now=NOW)
        self.assertTrue(report["statistics"]["actions"])
        # Resolving an overlap is relocation, never weekly time saved.
        self.assertEqual(report["statistics"]["net_minutes"],0)

    def test_unknown_workload_and_exclusive_alternatives_are_not_zero_savings(self):
        for description in ("Можно заменить встречу письменным результатом",
                            "Можно сократить встречу до 30 мин. Можно заменить встречу письменным результатом за 20 мин"):
            stats = analyze([work(description=description)], now=NOW)["statistics"]
            self.assertFalse(stats["complete"])
            self.assertIsNone(stats["net_minutes"])

    def test_push_shows_actual_proposal_when_no_original_conflict(self):
        report = analyze([work(title="Совещание проекта",description="Можно сократить встречу до 30 мин без дополнительной подготовки")],now=NOW)
        push = render(report)[2]
        self.assertIn("Совещание проекта",push)
        self.assertIn("10:30",push)
        self.assertIn("+30 мин",push)
        self.assertLessEqual(len(push),1024)


class PrivacyTests(unittest.TestCase):
    def test_working_copy_allows_public_but_leaks_no_private_narrative(self):
        private=work("private",source_id="google",title="Встреча SECRET_TITLE",description="SECRET_DESCRIPTION",
                     location="SECRET_LOCATION",attendees=(("secret-person@example.test","SECRET_NAME"),))
        public=work("work",start="11:00",end="12:00",priority=1,title="Встреча PUBLIC",description="Можно сократить встречу до 30 мин без дополнительной подготовки")
        report=analyze([private,public],now=NOW)
        report["changes"].append("SECRET_HISTORY")
        report["significant_dates"].append("SECRET_BIRTHDAY")
        report["issues"].append("SECRET_ISSUE")
        before=json.dumps(report,ensure_ascii=False,sort_keys=True)
        body,html=render_working(report)
        for marker in ("SECRET", "secret-person", "google", "icloud"):
            self.assertNotIn(marker,body);self.assertNotIn(marker,html)
        self.assertIn("PUBLIC",body);self.assertIn("занято",body)
        self.assertEqual(json.dumps(report,ensure_ascii=False,sort_keys=True),before)
        from calendar_digest.optimization_concise import details
        self.assertIn("SECRET_TITLE",details(report)[0])

    def test_legacy_and_missing_provenance_never_forward_freeform_text(self):
        report=analyze([work()],now=NOW)
        report["schema"]=1
        report["recommendations"]=[dict(problem="SECRET",date="2026-12-04",action="SECRET",confirm="SECRET")]
        self.assertNotIn("SECRET",render_working(report)[0])


class MetadataTests(unittest.TestCase):
    def test_attendee_and_description_overrides_do_not_change_digest_contract(self):
        source=resource(ical_event("x","DTSTART:20261204T070000Z","DURATION:PT1H","RRULE:FREQ=DAILY;COUNT=2",
                                   "DESCRIPTION:Исполнитель: other@example.test","ATTENDEE;CN=Other Person:mailto:other@example.test"),
                        ical_event("x","RECURRENCE-ID:20261205T070000Z","DTSTART:20261205T080000Z","DURATION:PT1H",
                                   "DESCRIPTION:Исполнитель: me@example.test","ATTENDEE:mailto:me@example.test"))
        week=select_week([source],NOW.date().replace(day=4))
        self.assertEqual(week[0][1].events[0].attendees,(("other@example.test","Other Person"),))
        self.assertEqual(week[1][1].events[0].attendees,(("me@example.test",""),))
        self.assertIn("me@example.test",week[1][1].events[0].description)
