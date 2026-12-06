"""Approved actual-free-time regressions, classification and short mail delivery."""
from dataclasses import replace
from email import message_from_bytes
from email.policy import default
import json
import unittest
from calendar_digest.optimization import analyze,render
from calendar_digest.optimization_classification import classify
from calendar_digest.optimization_statistics import event_id
from calendar_digest.optimization_concise import details
from calendar_digest.optimization_working_copy import render_working
from test_optimization_v2 import work,control,NOW


def shorten(e,end='10:30',prep=0):
    return dict(event_id=event_id(e),kind='shorten',start=e.start,end=e.start[:11]+end+':00+03:00',preparation_minutes=prep)


class ActualFreeTimeTests(unittest.TestCase):
    def test_board_overlap_removed_is_zero_saving(self):
        a=work(title='ОС ААМ',start='09:30',end='11:00')
        b=work('board',title='Выезд. Заседание Совета директоров Банка',start='10:30',end='13:00')
        r=analyze([a,b],now=NOW,scenario_actions=[shorten(a)])
        s=r['statistics'];x=s['actions'][0]
        self.assertEqual(classify(b).kind,'meeting');self.assertTrue(classify(b).offsite)
        self.assertEqual((x['nominal_minutes'],x['week_net_minutes'],x['overlap_minutes_removed']),(30,0,30))
        self.assertEqual(s['net_minutes'],0)
        self.assertEqual(s['days'][0]['changed_windows'],[])
        self.assertEqual(render(r), ('', '', ''))

    def test_personal_occupancy_also_prevents_fake_saving(self):
        a=work();b=work('private',source_id='icloud',title='PRIVATE',start='10:30',end='12:00',analysis_categories=('personal',))
        s=analyze([a,b],now=NOW,scenario_actions=[shorten(a)])['statistics']
        self.assertEqual(s['net_minutes'],0)

    def test_buffers_absorb_part_of_shortening(self):
        a=work();b=work('b',start='11:15',end='12:00')
        s=analyze([a,b],now=NOW,scenario_actions=[shorten(a)])['statistics']
        self.assertEqual(s['actions'][0]['nominal_minutes'],30)
        self.assertEqual(s['net_minutes'],15)

    def test_unrelated_unknown_does_not_hide_valid_effect(self):
        a=work();u=work('u',source_id='icloud',title='Unknown',start='16:00',end='17:00')
        s=analyze([a,u],now=NOW,scenario_actions=[shorten(a)])['statistics']
        self.assertEqual(s['net_minutes'],30)

    def test_unknown_overlapping_new_free_interval_blocks_claim(self):
        a=work();u=work('u',source_id='icloud',title='Unknown',start='10:30',end='11:30')
        s=analyze([a,u],now=NOW,scenario_actions=[shorten(a)])['statistics']
        self.assertIsNone(s['net_minutes']);self.assertIsNone(s['actions'][0]['week_net_minutes'])

    def test_missing_source_never_claims_free_time_even_without_actions(self):
        r=analyze([work()],now=NOW,complete=False,scenario_actions=[])
        self.assertIsNone(r['statistics']['net_minutes'])
        self.assertIn('неполный',render(r)[2]);self.assertIn('не подтверждено',render(r)[2])

    def test_known_preparation_subtracted_and_no_unallocated_slot_promised(self):
        e=work();s=analyze([e],now=NOW,scenario_actions=[shorten(e,prep=15)])['statistics']
        self.assertEqual(s['net_minutes'],15)
        self.assertEqual(s['days'][0]['changed_windows'],[])
        self.assertFalse(s['availability_complete'])
        self.assertIsNone(s['after']['total']['window_minutes'])

    def test_unknown_or_invalid_preparation_not_zero(self):
        e=work()
        for prep in (None,-1,True,'0'):
            with self.subTest(prep=prep):
                s=analyze([e],now=NOW,scenario_actions=[shorten(e,prep=prep)])['statistics']
                self.assertIsNone(s['net_minutes']);self.assertEqual(s['unassessed_actions'],1)

    def test_move_cannot_earn_weekly_saving_by_merging_occupancy(self):
        a=work();b=work('b',day=7)
        move=dict(event_id=event_id(a),kind='move',start=b.start,end=b.end)
        s=analyze([a,b],now=NOW,scenario_actions=[move])['statistics']
        self.assertEqual(s['net_minutes'],0)
        self.assertEqual(s['actions'][0]['week_net_minutes'],0)

    def test_joint_effect_is_not_sum_of_independent_alternatives(self):
        a=work();b=work('b',start='10:30',end='11:30')
        s=analyze([a,b],now=NOW,scenario_actions=[shorten(a),shorten(b,end='11:00')])['statistics']
        self.assertEqual(sum(a['week_net_minutes'] for a in s['actions']),s['net_minutes'])
        self.assertLess(s['net_minutes'],60)

    def test_no_guessed_shortening_without_agenda(self):
        e=work(title='Совещание проекта',recurring=True)
        self.assertEqual(analyze([e],now=NOW)['statistics']['actions'],[])

    def test_explicit_total_replacement_work_is_deducted(self):
        e=work(description='Можно заменить встречу письменным результатом за 20 мин')
        s=analyze([e],now=NOW)['statistics']
        self.assertEqual(s['net_minutes'],40)
        self.assertEqual(s['actions'][0]['replacement_minutes'],20)


class RecordTypeTests(unittest.TestCase):
    def test_reminder_and_control_never_become_meetings_from_calendar_or_label(self):
        a=work()
        for title in ['Напоминание_Совещание завтра','Напомнить: встреча','Контроль: встреча','Организовать встречу','Подготовить повестку','Save Напоминание_Встреча','Выезд. Save Напоминание_Встреча']:
            e=work('r',title=title,analysis_categories=('meeting',))
            c=classify(e);self.assertFalse(c.occupies,title)
            s=analyze([a,e],now=NOW,scenario_actions=[shorten(a)])['statistics']
            self.assertEqual(s['net_minutes'],30);self.assertEqual(s['before']['total']['conflicts'],0)

    def test_reminder_duration_is_not_duration_of_referenced_meeting(self):
        e=work(title='Напоминание_Совещание 12 декабря 10:00',start='09:00',end='18:00')
        r=analyze([e],now=NOW)
        self.assertEqual(r['statistics']['before']['total']['meeting_minutes'],0)
        self.assertEqual(r['statistics']['actions'],[])

    def test_save_and_offsite_independent_of_marker_order(self):
        for title in ['Save Выезд. Встреча с коллегой','Выезд. Save Встреча с коллегой','(ВЫЕЗД) Деловой завтрак']:
            e=work(title=title);c=classify(e)
            self.assertEqual(c.kind,'meeting');self.assertTrue(c.offsite)
            self.assertEqual(c.provisional,'Save' in title)
        e=work(title='Save Выезд. Встреча с коллегой',description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        self.assertEqual(analyze([e],now=NOW)['statistics']['actions'],[])
        self.assertEqual(analyze([e],now=NOW,scenario_actions=[shorten(e)])['statistics']['actions'],[])

    def test_ambiguous_agenda_and_event_never_prove_meeting(self):
        for title in ['Повестка встречи с АИА','Бронирование сотрудники статус','Непонятная запись','Выезд. ГенКонф. Регистрация','Чистка фильтров (дом, баня, система полива)']:
            self.assertEqual(classify(work(title=title)).kind,'unknown')
        self.assertEqual(classify(work(title='Выезд')).kind,'travel')

    def test_control_responsibility_preserved(self):
        self.assertEqual(classify(control('Подготовить результат')).responsibility,'owner')


class ConciseDeliveryTests(unittest.TestCase):
    def report(self):
        a=work(title='Совещание PUBLIC',description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        private=work('p',source_id='icloud',title='PRIVATE',analysis_categories=('personal',),start='15:00',end='16:00')
        return analyze([a,private],now=NOW)

    def test_short_mail_and_complete_separate_attachment(self):
        r=self.report();body,html,push=render(r,forward_url='https://example.test/owner')
        self.assertEqual(r['schema'],6);self.assertLess(len(body.split()),250)
        self.assertIn('30 мин',push);self.assertLessEqual(len(push),1024)
        self.assertNotIn('Плотность',body);self.assertNotIn('Плотность',details(r)[0])
        self.assertIn('Потенциал при принятии',body);self.assertIn('Отправить по почте',html)
        self.assertEqual(len(r['statistics']['actions']),1)

    def test_all_mail_paths_attach_same_report_and_redact_external(self):
        from calendar_digest.optimization_automation import _email
        from calendar_digest.smtp_delivery import MailSettings
        from calendar_digest.optimization_concise import attach_details
        from email.message import EmailMessage
        r=self.report()
        account=MailSettings(username='telegrampb@yandex.ru',password='test',recipient='brusser@mail.ru')
        raw=_email(r,'daily-test','digest',account,test=False,forward_url='https://example.test/owner')
        m=message_from_bytes(raw,policy=default);attachments=list(m.iter_attachments())
        self.assertEqual(len(attachments),1);self.assertEqual(attachments[0].get_filename(),'schedule-details.html')
        before=json.dumps(r,sort_keys=True)
        ext=EmailMessage();ext.set_content(render_working(r)[0]);attach_details(ext,r,external=True)
        for part in ext.walk():
            if not part.is_multipart():
                decoded=part.get_payload(decode=True).decode('utf-8')
                self.assertNotIn('PRIVATE',decoded);self.assertNotIn('https://example.test/owner',decoded)
        self.assertEqual(json.dumps(r,sort_keys=True),before)

    def test_escaped_title_and_no_placeholder_statistics(self):
        e=work(title='Встреча <script>',description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        body,html,push=render(analyze([e],now=NOW))
        self.assertNotIn('<script>',html);self.assertIn('&lt;script&gt;',html)
        self.assertNotIn('+X',push)

    def test_old_frozen_schema4_keeps_original_renderer(self):
        from calendar_digest.optimization_presentation_v4 import render_plan
        r=self.report();r['schema']=4
        self.assertEqual(render(r),render_plan(r))
