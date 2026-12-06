"""Positive-only publication, recalculated attribution and durable silence."""
from dataclasses import replace
from datetime import timedelta
from email import message_from_bytes
from email.policy import default
import json
import unittest
from unittest.mock import patch

from calendar_digest.optimization import analyze, render
from calendar_digest.optimization_concise import details
from calendar_digest.optimization_store import store
from calendar_digest import optimization_automation as app
from calendar_digest.optimization_statistics import event_id
from calendar_digest.push_transport import PushError
from test_optimization_v2 import work, control, NOW
from test_optimization_v5 import shorten
import test_optimization_automation as automation_tests


class PositivePlanTests(unittest.TestCase):
    def test_overlap_relief_and_all_moves_have_no_publication(self):
        a = work(title='ОС ААМ', start='09:30', end='11:00')
        b = work('board', start='10:30', end='13:00')
        for action in [shorten(a), dict(event_id=event_id(a), kind='move',
                                       start='2026-12-07T16:00:00+03:00', end='2026-12-07T17:30:00+03:00')]:
            r = analyze([a,b], now=NOW, scenario_actions=[action])
            self.assertEqual(r['publication']['mode'], 'none')
            self.assertEqual(render(r), ('','',''))
            self.assertEqual(details(r), ('',''))

    def test_hidden_move_cannot_support_positive_shortening(self):
        a=work(); b=work('b',start='10:30',end='12:00')
        move=dict(event_id=event_id(b),kind='move',start='2026-12-07T10:30:00+03:00',end='2026-12-07T12:00:00+03:00')
        r=analyze([a,b],now=NOW,scenario_actions=[move,shorten(a)])
        self.assertEqual(r['statistics']['net_minutes'],30)
        self.assertEqual(r['publication']['mode'],'none')
        self.assertEqual(r['publication']['plan']['net_minutes'],0)

    def test_hidden_zero_shortening_cannot_support_later_action(self):
        a=work(); b=work('b',start='10:30',end='11:30')
        r=analyze([a,b],now=NOW,scenario_actions=[shorten(a),shorten(b,end='11:00')])
        s=r['publication']['plan']
        self.assertGreater(s['net_minutes'],0)
        self.assertTrue(all(a['week_net_minutes']>0 for a in s['actions']))
        self.assertEqual(sum(a['week_net_minutes'] for a in s['actions']),s['net_minutes'])
        self.assertEqual(s['net_minutes'],30)

    def test_at_most_three_ranked_actions_and_exact_visible_sum(self):
        events=[work(str(i),day=d,start=f'{h:02d}:00',end=f'{h+1:02d}:00',
                     description=f'Можно сократить встречу до {target} мин без дополнительной подготовки')
                for i,(d,h,target) in enumerate([(7,9,10),(4,9,45),(4,11,30),(4,13,20),(4,15,50)])]
        r=analyze(events,now=NOW);s=r['publication']['plan']
        self.assertEqual([a['week_net_minutes'] for a in s['actions']],[40,30,15])
        self.assertEqual(s['net_minutes'],85)
        self.assertEqual(s['days'][0]['net_minutes'],85)
        body,html,push=render(r)
        self.assertEqual(body.count('Потенциал при принятии'),1)
        self.assertEqual(push.count('Потенциал при принятии'),1)
        self.assertIn('1 ч 25 мин',body)
        self.assertNotIn('Условие',html);self.assertNotIn('<table',html)

    def test_preparation_deducted_negative_and_unknown_not_published(self):
        a=work()
        for prep,mode,gain in [(15,'positive',15),(30,'none',0),(40,'none',0),(None,'incomplete',0)]:
            r=analyze([a],now=NOW,scenario_actions=[shorten(a,prep=prep)])
            self.assertEqual(r['publication']['mode'],mode)
            self.assertEqual(r['publication']['plan']['net_minutes'],gain)
            if mode=='positive':
                self.assertEqual(r['publication']['plan']['days'][0]['changed_windows'],[])

    def test_zero_candidates_do_not_exhaust_quota_before_positive_one(self):
        events=[]
        for i,h in enumerate((9,12,15)):
            events += [work(str(i),start=f'{h:02d}:00',end=f'{h+1:02d}:00',
                            description='Можно сократить встречу до 30 мин без дополнительной подготовки'),
                       work('block'+str(i),start=f'{h:02d}:30',end=f'{h+2:02d}:00',priority=1)]
        events.append(work('useful',day=7,description='Можно сократить встречу до 30 мин без дополнительной подготовки'))
        p=analyze(events,now=NOW)['publication']
        self.assertEqual(p['mode'],'positive')
        self.assertEqual(p['plan']['net_minutes'],30)
        self.assertEqual([a['event_id'] for a in p['plan']['actions']],[event_id(events[-1])])

    def test_reminders_controls_save_and_unrelated_questions_not_in_report(self):
        a=work(description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        r=analyze([a,replace(control('Напоминание NOISE'),uid='reminder'),control('СЛ. NOISE'),
                   work('save',title='Save Встреча NOISE',day=7),
                   work('trip',title='Выезд. Встреча NOISE',start='16:00',end='17:00')],now=NOW)
        for text in (*render(r),*details(r)):
            self.assertNotIn('NOISE',text)
        self.assertEqual(r['publication']['plan']['net_minutes'],30)
        self.assertTrue(r['operations']['save']);self.assertTrue(r['operations']['trips'])

    def test_selected_sum_not_poisoned_by_unrelated_unassessed_action(self):
        a=work(description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        b=work('b',day=7,description='Можно заменить встречу письменным результатом')
        r=analyze([a,b],now=NOW)
        self.assertIsNone(r['statistics']['net_minutes'])
        self.assertEqual(r['publication']['plan']['net_minutes'],30)
        self.assertEqual(len(r['publication']['plan']['actions']),1)

    def test_missing_source_and_touching_unknown_never_claim_zero_or_gain(self):
        a=work(description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        u=work('u',source_id='icloud',title='Неизвестно',start='10:30',end='11:30')
        for events,complete in [([a],False),([a,u],True)]:
            r=analyze(events,now=NOW,complete=complete)
            self.assertEqual(r['publication']['mode'],'incomplete')
            body,html,push=render(r)
            self.assertNotIn('0 мин',body);self.assertNotIn('Высвободится',body)
            self.assertNotIn('<table',html);self.assertEqual(details(r),('',''))

    def test_old_frozen_schema5_keeps_previous_renderer_and_details(self):
        from calendar_digest.optimization_concise import render_plan
        r=analyze([work()],now=NOW);r['schema']=5
        self.assertEqual(render(r),render_plan(r))
        self.assertIn('Плотность',details(r)[0])

    def test_week_only_result_has_no_zero_tomorrow(self):
        r=analyze([work(day=7,description='Можно сократить встречу до 30 мин без дополнительной подготовки')],now=NOW)
        for text in render(r):
            self.assertNotIn('завтра 0',text)
            self.assertIn('7 дней 30 мин',text)


class PositiveDeliveryTests(unittest.TestCase):
    setUp = automation_tests.AutomationTests.setUp
    clock = automation_tests.AutomationTests.clock
    report = automation_tests.AutomationTests.report
    accept_email = automation_tests.AutomationTests.accept_email
    accept_push = automation_tests.AutomationTests.accept_push
    cycle = automation_tests.AutomationTests.cycle
    def test_zero_suppresses_both_channels_without_credentials_or_link(self):
        self.collect.side_effect=lambda *a,**kw: dict(analyze([],now=self.now),collected_at=self.now.isoformat())
        with patch.object(app.MailSettings,'from_environment') as mail, patch.object(app.PushoverSettings,'from_environment') as push:
            first=self.cycle(); self.cycle()
            self.assertEqual({r['state'] for r in first['deliveries'].values()},{'suppressed_zero'})
            self.assertEqual({r['attempts'] for r in first['deliveries'].values()},{0})
            mail.assert_not_called();push.assert_not_called()
        self.email.assert_not_called();self.push.assert_not_called()
        with store(self.directory) as journal:
            self.assertEqual(journal.db.execute('SELECT count(*) FROM forward_links').fetchone()[0],0)
        self.assertEqual(self.collect.call_count,1)

    def test_incomplete_alert_deduplicates_channels_across_days_and_recovers(self):
        def incomplete(*a,**kw): return dict(analyze([],now=self.now,complete=False),collected_at=self.now.isoformat())
        self.collect.side_effect=incomplete
        self.push.side_effect=PushError('offline',retryable=True)
        self.cycle()
        self.now+=timedelta(days=1)
        self.push.side_effect=self.accept_push
        result=self.cycle()
        self.assertEqual(result['deliveries']['email']['state'],'suppressed_duplicate')
        self.assertEqual(result['deliveries']['push']['state'],'accepted')
        self.assertEqual(self.email.call_count,1)
        self.now+=timedelta(days=1);self.cycle()
        self.assertEqual(self.email.call_count,1);self.assertEqual(self.push.call_count,2)
        self.now+=timedelta(days=1)
        self.collect.side_effect=lambda *a,**kw: dict(analyze([],now=self.now),collected_at=self.now.isoformat())
        self.cycle()  # a successful zero report re-arms, but sends nothing
        self.now+=timedelta(days=1);self.collect.side_effect=incomplete;self.cycle()
        self.assertEqual(self.email.call_count,2);self.assertEqual(self.push.call_count,3)

    def test_incomplete_crash_after_checkpoint_is_not_replayed_next_day(self):
        self.collect.side_effect=lambda *a,**kw: dict(analyze([],now=self.now,complete=False),collected_at=self.now.isoformat())
        def crash(*a,before_data): before_data();raise SystemExit()
        self.email.side_effect=crash
        with self.assertRaises(SystemExit): self.cycle()
        self.now+=timedelta(days=1);self.email.side_effect=self.accept_email
        self.assertEqual(self.cycle()['deliveries']['email']['state'],'suppressed_duplicate')
        self.assertEqual(self.email.call_count,1)

    def test_incomplete_email_has_no_attachment_or_forward_link(self):
        self.collect.side_effect=lambda *a,**kw: dict(analyze([],now=self.now,complete=False),collected_at=self.now.isoformat())
        self.cycle()
        m=message_from_bytes(self.email.call_args.args[1],policy=default)
        self.assertEqual(list(m.iter_attachments()),[])
        self.assertIn('недоступен',str(m['Subject']))
        self.assertIsNone(self.push.call_args.kwargs['url'])
        self.assertNotIn('/recommendations/',m.get_body(preferencelist=('plain',)).get_content())

    def test_preview_zero_and_explicit_test_still_silent(self):
        self.collect.side_effect=lambda *a,**kw: dict(analyze([],now=self.now),collected_at=self.now.isoformat())
        preview=app.preview(self.directory,clock=self.clock)
        self.assertFalse(preview['forward_button_ready']);self.assertNotIn('details',preview['files'])
        r=app.send_test(self.directory,report_id=preview['report_id'],acknowledge_preview=True,clock=self.clock)
        self.assertEqual(r['disposition'],'none')
        self.email.assert_not_called();self.push.assert_not_called()

    def test_manual_forward_cannot_bypass_zero_filter(self):
        from calendar_digest import optimization_forward as forwarding
        from calendar_digest.optimization_store import OptimizationError
        with store(self.directory) as journal:
            journal.save('zero',analyze([],now=self.now))
            url=forwarding.issue_url(journal,'zero',now=self.now)
            with self.assertRaises(OptimizationError):
                forwarding.forward(journal,url.rsplit('/',1)[-1],clock=self.clock,
                                   secret='s'*32,expected_sender='sender@example.test',recipient='pabs@gazprombank.ru')
            self.assertEqual(journal.receipts('zero'),{})
