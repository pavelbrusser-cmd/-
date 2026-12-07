"""Approved scope, privacy, calendar boundaries and independent transports."""
from dataclasses import replace
from datetime import datetime,timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from calendar_digest.optimization import analyze,render,Policy,MOSCOW
from calendar_digest.optimization_store import store
from calendar_digest.optimization_working_copy import render_working
from calendar_digest import optimization_automation as app, optimization_scheduler as scheduler
from calendar_digest import secretary_automation as shared
from calendar_digest import optimization_forward as forward
from calendar_digest.secretary_reports import marked
from calendar_digest.smtp_delivery import MailSettings,SMTPDeliveryError,SMTPDeliveryUncertain
from calendar_digest.push_transport import PushoverSettings,PushError
from test_optimization_v2 import work,control,NOW


class ListsAndWindows(unittest.TestCase):
    def test_exact_30_after_buffers_and_disjoint_buckets(self):
        events=[work(start="09:00",end="10:00",priority=1),work("b",start="11:00",end="12:00",priority=1)]
        r=analyze(events,now=NOW)
        self.assertEqual(r["days"][0]["windows"][0]["minutes"],30)
        body,html,push=render(r)
        from calendar_digest.optimization_concise import details
        appendix=details(r)[0]
        self.assertEqual(appendix, "")
        self.assertEqual((body, html, push), ("", "", ""))
        self.assertEqual(r["statistics"]["net_minutes"],0)
        r=analyze([events[0],replace(events[1],start="2026-12-04T10:59:00+03:00")],now=NOW)
        self.assertTrue(all(w["minutes"]>=30 for w in r["days"][0]["windows"]))
        self.assertEqual(len(r["days"][0]["windows"]),1)
        with self.assertRaises(ValueError): Policy(minimum_minutes=29)

    def test_control_responsibility_never_books_time_explicit_work_does(self):
        for task in [control("Подготовить"),control("СЛ. Подготовить"),control("ХХ. Подготовить")]:
            r=analyze([work(priority=1),task],now=NOW)
            self.assertEqual(r["statistics"]["before"]["total"]["conflicts"],0)
            self.assertTrue(r["statistics"]["availability_complete"])
        task=control("Личная работа: подготовить",analysis_categories=("control","work_block"))
        r=analyze([work(priority=1),task],now=NOW)
        self.assertEqual(r["statistics"]["before"]["total"]["conflicts"],1)
        self.assertEqual(r["statistics"]["before"]["total"]["meeting_minutes"],60)

    def test_save_accepted_still_listed_trip_and_reminder_markers_private_excluded(self):
        events=[work(title="[sAvE the date] Встреча",participation="ACCEPTED"),
                work("b",title="(ВЫЕЗД) Переговоры",location="Адрес встречи"),
                work("c",title="Напоминание_Проверить",day=7),
                work("d",title="Выезд Save Напоминание PRIVATE",source_id="icloud"),
                work("e",title="Выезд Save Напоминание PRIVATE_GOOGLE",source_id="google"),
                work("f",title="Save отменено",event_status="CANCELLED"),
                work("g",title="Выезд отклонён",participation="DECLINED")]
        r=analyze(events,now=NOW);ops=r["operations"]
        self.assertEqual({k:len(v) for k,v in ops.items()},{"save":1,"trips":1,"reminders":1,"urgent":0})
        for output in render_working(r):
            self.assertNotIn("PRIVATE",output)
            self.assertEqual(output, "")
        from calendar_digest.optimization_concise import details
        for output in details(r,external=True):
            self.assertEqual(output, "")
        self.assertEqual(render(r), ("", "", ""))
        self.assertFalse(marked("unsaved","Save"))

    def test_weekly_includes_remaining_friday_and_seven_days_not_past_or_private(self):
        now=datetime(2026,12,4,15,tzinfo=MOSCOW)
        events=[work("a",title="Напоминание сегодня",start="16:00",end="17:00"),
                work("b",title="Напоминание прошедшее",start="10:00",end="11:00"),
                work("c",title="Напоминание выходной",day=5),
                work("d",title="Напоминание пятница",day=11),
                work("e",title="Напоминание за горизонтом",day=12)]
        r=analyze(events,now=now);r["notice_kind"]="weekly"
        self.assertEqual(len(r["operations"]["urgent"]),1)
        self.assertEqual(len(r["operations"]["reminders"]),2)
        body,html,push=render(r)
        self.assertIn("сегодня",body);self.assertNotIn("прошедшее",body);self.assertNotIn("за горизонтом",body)
        self.assertLessEqual(len(push),1024)

    def test_missing_sources_do_not_claim_empty_lists_or_windows(self):
        r=analyze([],now=NOW,complete=False);r["notice_kind"]="weekly"
        body,_,push=render(r)
        self.assertIn("не полностью",body);self.assertNotIn("Записей нет",body)
        self.assertIn("неполны",push)
        self.assertTrue(all(not d["windows"] for d in r["statistics"]["days"]))

    def test_reminder_uses_explicit_executor_not_owner_presence(self):
        from test_optimization_v2 import OWNER,OTHER
        events=[work(title="Напоминание проверить",attendees=(OWNER,OTHER),description="Исполнитель: "+OTHER[0]),
                work("b",title="Напоминание без исполнителя",attendees=(OWNER,))]
        items=analyze(events,now=NOW)["operations"]["reminders"]
        by_title={i["title"]:i for i in items}
        self.assertEqual(by_title["Напоминание проверить"]["executors"],[OTHER[0]])
        self.assertEqual(by_title["Напоминание без исполнителя"]["executors"],[])


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now=datetime(2026,12,4,15,tzinfo=MOSCOW)
        self.enterContext(patch.dict("os.environ",{"OPTIMIZATION_ENABLED":"true","DIGEST_PUBLIC_URL":"https://calendar.example.test","DIGEST_ACTION_SECRET":"x"*32},clear=True))
        self.enterContext(patch.object(MailSettings,"from_environment",return_value=MailSettings(shared.SENDER,"password",shared.CC)))
        self.enterContext(patch.object(PushoverSettings,"from_environment",return_value=PushoverSettings("a"*30,"b"*30,"iphone","ab"*32)))
        self.emails=self.enterContext(patch.object(shared,"submit_message",side_effect=lambda *a,before_data:before_data()))
        self.push=self.enterContext(patch.object(shared,"send_notification",side_effect=lambda *a,before_send,**kw:before_send()))
        self.collect=self.enterContext(patch.object(app,"_collect",side_effect=self.report))

    def report(self,*a,**kw):
        r=analyze([work(title="Напоминание проверка",day=7)],now=self.now)
        r["collected_at"]=self.now.isoformat()
        return r

    def cycle(self): return app.cycle(self.root,clock=lambda:self.now)

    def test_friday_to_cc_same_report_push_no_owner_capability_and_no_replay(self):
        r=self.cycle()
        self.assertEqual([c.args[0].recipient for c in self.emails.call_args_list],[shared.TO,shared.CC])
        mime=[BytesParser(policy=policy.default).parsebytes(c.args[1]) for c in self.emails.call_args_list]
        self.assertEqual(self.emails.call_args_list[0].args[1],self.emails.call_args_list[1].args[1])
        self.assertEqual(str(mime[0]["To"]),shared.TO);self.assertEqual(str(mime[0]["Cc"]),shared.CC)
        self.assertEqual(mime[0]["X-Schedule-Report"],r["digest"])
        self.assertNotIn("/recommendations/",mime[0].get_body(preferencelist=("plain",)).get_content())
        self.assertNotIn("url",self.push.call_args.kwargs)
        self.cycle();self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,1)
        self.assertTrue(self.collect.call_args.kwargs["include_today"])

    def test_copy_failure_retries_only_copy_push_is_independent(self):
        def send(account,body,*,before_data):
            if account.recipient==shared.CC: raise SMTPDeliveryError("offline",retryable=True)
            before_data()
        self.emails.side_effect=send
        first=self.cycle();self.assertEqual(first["deliveries"]["email"]["state"],"accepted")
        self.assertEqual(first["deliveries"]["email_cc"]["state"],"retry")
        self.now+=timedelta(minutes=5)
        self.emails.side_effect=lambda *a,before_data:before_data()
        self.cycle();self.assertEqual(self.emails.call_count,3);self.assertEqual(self.push.call_count,1)
        self.assertEqual(self.emails.call_args.args[0].recipient,shared.CC)

    def test_weekly_test_uses_friday_format_without_consuming_friday_delivery(self):
        from calendar_digest.email_encoding import has_base64
        preview = app.preview(self.root, kind="weekly", clock=lambda: self.now)
        self.emails.assert_not_called(); self.push.assert_not_called()
        checked = app.send_test(self.root, report_id=preview['report_id'],
                                acknowledge_preview=True, clock=lambda: self.now)
        self.assertTrue(all(d['state'] == 'accepted' for d in checked['deliveries'].values()))
        raw_test = self.emails.call_args_list[0].args[1]
        test_mime = BytesParser(policy=policy.default).parsebytes(raw_test)
        self.assertFalse(has_base64(test_mime))
        for part in test_mime.walk():
            if not part.is_multipart():
                self.assertEqual(part['Content-Transfer-Encoding'], '8bit')
                self.assertEqual(part.get_content_charset(), 'utf-8')
        app.send_test(self.root, report_id=preview['report_id'],
                      acknowledge_preview=True, clock=lambda: self.now)
        self.assertEqual(self.emails.call_count, 2); self.assertEqual(self.push.call_count, 1)
        scheduled = self.cycle()
        self.assertNotEqual(scheduled['report_id'], checked['report_id'])
        self.assertEqual(self.emails.call_count, 4); self.assertEqual(self.push.call_count, 2)
        friday = BytesParser(policy=policy.default).parsebytes(self.emails.call_args_list[2].args[1])
        self.assertNotEqual(friday['Message-ID'], test_mime['Message-ID'])
        self.assertEqual(str(friday['Subject']), str(test_mime['Subject']))
        self.assertFalse(friday.is_multipart())
        self.assertIsNone(friday.get_body(preferencelist=('html',)))
        for kind in ('plain',):
            self.assertEqual(friday.get_body(preferencelist=(kind,)).get_content(),
                             test_mime.get_body(preferencelist=(kind,)).get_content())

    def test_uncertain_main_never_replayed_copy_and_push_delivered(self):
        def send(account,body,*,before_data):
            before_data()
            if account.recipient==shared.TO: raise SMTPDeliveryUncertain("unknown")
        self.emails.side_effect=send
        result=self.cycle();self.assertEqual(result["deliveries"]["email"]["state"],"uncertain")
        self.now+=timedelta(minutes=5);self.cycle()
        self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,1)

    def test_push_retry_never_replays_two_accepted_email_copies(self):
        self.push.side_effect=PushError("offline",retryable=True)
        result=self.cycle();self.assertEqual(result["deliveries"]["push"]["state"],"retry")
        self.now+=timedelta(minutes=5)
        self.push.side_effect=lambda *a,before_send,**kw:before_send()
        self.cycle();self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,2)

    def test_changed_sender_fails_closed_but_push_remains_independent(self):
        with patch.object(MailSettings,"from_environment",return_value=MailSettings("pb@yandex.ru","password",shared.CC)):
            result=self.cycle()
        self.emails.assert_not_called()
        self.assertEqual(result["deliveries"]["email"]["state"],"failed")
        self.assertEqual(result["deliveries"]["email_cc"]["state"],"failed")
        self.assertEqual(result["deliveries"]["push"]["state"],"accepted")

    def test_crash_after_copy_checkpoint_does_not_repeat_copy_on_restart(self):
        def send(account,body,*,before_data):
            before_data()
            if account.recipient==shared.CC: raise SystemExit()
        self.emails.side_effect=send
        with self.assertRaises(SystemExit): self.cycle()
        self.emails.side_effect=lambda *a,before_data:before_data()
        result=self.cycle()
        self.assertEqual(result["deliveries"]["email_cc"]["state"],"uncertain")
        self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,1)

    def test_exact_schedule_and_no_weekday_or_after_cutoff_dispatch(self):
        for hour,minute,weekday,expected in [(14,39,4,False),(14,40,4,False),(15,0,4,True),(15,29,4,True),(15,30,4,False),(15,0,3,False)]:
            with tempfile.TemporaryDirectory() as root:
                self.now=datetime(2026,12,4 if weekday==4 else 3,hour,minute,tzinfo=MOSCOW)
                self.emails.reset_mock();self.push.reset_mock()
                app.cycle(Path(root),clock=lambda:self.now)
                self.assertEqual(self.emails.called,expected)
                self.assertEqual(self.push.called,expected)

    def test_collection_crossing_cutoff_cannot_send(self):
        self.now=self.now.replace(minute=19)
        def collect(*a,**kw):
            r=self.report();self.now=self.now.replace(minute=31);return r
        self.collect.side_effect=collect;self.cycle();self.emails.assert_not_called();self.push.assert_not_called()

    def test_collection_failure_fallback_announces_uncertainty(self):
        self.now=self.now.replace(minute=20);self.collect.side_effect=RuntimeError("private error")
        result=self.cycle()
        self.assertEqual(result["deliveries"]["push"]["state"],"accepted")
        raw=self.emails.call_args.args[1].decode();self.assertNotIn("private error",raw)
        mime=BytesParser(policy=policy.default).parsebytes(self.emails.call_args.args[1])
        self.assertIn("не полностью",mime.get_body(preferencelist=("plain",)).get_content())

    def test_empty_morning_does_not_send_and_frozen_skip_stays_skipped(self):
        self.now=self.now.replace(hour=9)
        with patch.object(app,"submit_message") as mail,patch.object(app,"send_notification") as push:
            self.cycle();self.cycle();mail.assert_not_called();push.assert_not_called()
        self.emails.assert_not_called()

    def test_morning_trip_sends_owner_only_with_push(self):
        self.now=self.now.replace(hour=9)
        def collect(*a,**kw):
            r=analyze([work(title="Выезд. Встреча",day=5)],now=self.now);r["collected_at"]=self.now.isoformat();return r
        self.collect.side_effect=collect
        def accepted(*args, before_send, **kwargs):
            before_send()
            return dict(state="accepted", encrypted=True)
        with patch.object(app,"submit_message",side_effect=lambda *a,before_data:before_data()) as mail,patch.object(app,"send_notification",side_effect=accepted) as push:
            result = self.cycle();self.assertEqual(mail.call_args.args[0].recipient,shared.CC);self.assertEqual(push.call_count,1)
            self.assertEqual(result['deliveries']['push']['state'], 'accepted')
            self.assertEqual(push.call_args.kwargs['priority'], 0)
            self.cycle();self.assertEqual(push.call_count, 1)
        self.emails.assert_not_called()

    def test_manual_secretary_dispatch_requires_authenticated_caller_gate_and_dedupes(self):
        r=analyze([work(day=5,description="Можно сократить встречу до 30 мин без дополнительной подготовки")],now=self.now);secret="x"*32
        with store(self.root) as journal:
            journal.save("manual",r)
            url=forward.issue_url(journal,"manual",now=self.now,base_url="https://calendar.example.test",secret=secret)
            token=url.rsplit("/",1)[-1]
            forward.read_link(journal,token,now=self.now,secret=secret)
            self.emails.assert_not_called();self.push.assert_not_called()
            for _ in range(2):
                self.assertEqual(forward.forward(journal,token,clock=lambda:self.now,secret=secret,expected_sender=shared.SENDER,recipient=shared.TO),"accepted")
            self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,1)

            self.assertIn("Потенциал при принятии",self.push.call_args.kwargs["message"])
            self.assertNotIn("недельная экономия 0",self.push.call_args.kwargs["message"])

    def test_owner_page_requires_post_and_csrf_for_new_shared_dispatch(self):
        from calendar_digest.action_web import create_app
        secret="x"*32
        with store(self.root) as journal:
            journal.save("web-manual",analyze([work(day=5,
                description="Можно сократить встречу до 30 мин без дополнительной подготовки")],now=self.now))
            url=forward.issue_url(journal,"web-manual",now=self.now,base_url="https://calendar.example.test",secret=secret)
        path=url.removeprefix("https://calendar.example.test")
        client=create_app(dict(TESTING=True,STATE_DIR=str(self.root),SECRET_KEY=secret,
            WEB_PASSWORD="test-password-"*3,OPTIMIZATION_CLOCK=lambda:self.now)).test_client()
        client.get(path);self.emails.assert_not_called()
        with client.session_transaction() as session: session.update(owner=True,csrf="csrf")
        page=client.get(path);self.assertIn("копией brusser@mail.ru",page.text)
        self.assertNotIn('value="pabs@gazprombank.ru"',page.text)
        self.emails.assert_not_called();self.push.assert_not_called()
        data=dict(operation="forward",sender=shared.SENDER,recipient=shared.TO)
        self.assertEqual(client.post(path,data=data).status_code,400)
        self.emails.assert_not_called()
        self.assertEqual(client.post(path,data=dict(data,csrf="csrf")).status_code,303)
        self.assertEqual(self.emails.call_count,2);self.assertEqual(self.push.call_count,1)
        client.get(path);self.assertEqual(self.emails.call_count,2)

    def test_supervisor_wakes_for_morning_and_friday_only(self):
        self.assertEqual(scheduler.job_timeout(self.now.replace(hour=8,minute=40)),1200)
        self.assertEqual(scheduler.job_timeout(self.now.replace(hour=14,minute=40)),1200)
        self.assertEqual(scheduler.job_timeout(self.now.replace(day=3,hour=14,minute=40)),0)
        self.assertEqual(scheduler.delay(self.now.replace(hour=8,minute=39)),60)
