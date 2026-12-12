"""Approved layout keeps complete facts, bank wire format and delivery scope."""
from copy import deepcopy
from datetime import datetime
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from html.parser import HTMLParser
import unittest

from calendar_digest.optimization import analyze, render, MOSCOW
from calendar_digest.optimization_automation import _email
from calendar_digest.optimization_concise import attach_details, details
from calendar_digest.optimization_positive_presentation import subject
from calendar_digest.optimization_working_copy import render_working
from calendar_digest.email_encoding import serialize_message, compatible_bytes
from calendar_digest.bank_email import is_plain_wire
from calendar_digest.smtp_delivery import MailSettings
from test_optimization_v2 import work, control, NOW, OWNER, OTHER
from test_optimization_v5 import shorten


class Text(HTMLParser):
    def __init__(self, value):
        super().__init__(); self.parts=[]; self.feed(value)
    def handle_data(self, value):
        self.parts.append(value)
    def words(self):
        return ' '.join(' '.join(self.parts).split())


def wire(report):
    body, html = render_working(report)
    m=EmailMessage()
    m['From']='telegrampb@yandex.ru'; m['To']='pabs@gazprombank.ru'; m['Cc']='brusser@mail.ru'
    m['Subject']=subject(report) if not report.get('notice_kind') else 'Пятничные напоминания · с '+report['first_day']
    m['Message-ID']='<design@example.test>'; m['X-Schedule-Report']='unchanged'
    m.set_content(body,charset='utf-8'); m.add_alternative(html,subtype='html',charset='utf-8')
    attach_details(m,report,external=True)
    return serialize_message(m)


class ReportDesignTests(unittest.TestCase):
    def test_summary_first_positive_days_and_complete_facts_match_html(self):
        events=[work('first',title='Встреча <проект>',description='Можно сократить встречу до 30 мин без дополнительной подготовки'),
                work('second',day=7,title='Встреча другого дня',description='Можно сократить встречу до 30 мин без дополнительной подготовки')]
        r=analyze(events,now=NOW); before=deepcopy(r)
        body,html,push=render(r,forward_url='https://example.test/forward?a=1&b=2')
        self.assertLess(body.index('Потенциал'),body.index('ЧТО ИЗМЕНИТЬ'))
        self.assertEqual(body.count('за 7 дней 1 ч'),1)
        self.assertIn('Завтра · 04.12 — 30 мин',body)
        self.assertIn('07.12 — 30 мин',body)
        self.assertNotIn('05.12 —',body); self.assertNotIn('0 мин.',body.replace('30 мин.',''))
        for line in body.splitlines():
            if line and not line.startswith(('---','Отправить по почте:')):
                self.assertIn(line.casefold(),Text(html).words().casefold())
        self.assertIn('href="https://example.test/forward?a=1&amp;b=2"',html)
        self.assertNotIn('<проект>',html); self.assertIn('&lt;проект&gt;',html)
        self.assertNotIn('<table',html); self.assertNotIn('#653b92',html)
        self.assertEqual(r,before); self.assertIn('Потенциал при принятии этих предложений',push)

    def test_costs_visible_without_duplicate_attachment_in_all_mail_paths(self):
        e=work(); r=analyze([e],now=NOW,scenario_actions=[shorten(e,prep=15)])
        body=render(r)[0]
        self.assertIn('Высвободится: 15 мин',body)
        self.assertIn('подготовка 15 мин',body)
        self.assertIn('Сокращение встречи: 30 мин',body)
        raw=_email(r,'design','same',MailSettings('telegrampb@yandex.ru','test','brusser@mail.ru'),test=False,forward_url=None)
        self.assertEqual(list(BytesParser(policy=default).parsebytes(raw).iter_attachments()),[])
        self.assertTrue(details(r)[0])  # detailed calculation remains accessible
        bank=wire(r); p=BytesParser(policy=default).parsebytes(bank)
        self.assertTrue(is_plain_wire(bank)); self.assertEqual(compatible_bytes(bank,recipient='brusser@mail.ru'),bank)
        self.assertEqual(p.get_content().count('за 7 дней 15 мин'),1)
        self.assertNotIn('schedule-details.html',p.get_content())
        self.assertIn('подготовка 15 мин',p.get_content())
        self.assertEqual(p['Message-ID'],'<design@example.test>')

    def test_replacement_work_is_visible_in_clean_effect(self):
        r=analyze([work(description='Можно заменить встречу письменным результатом за 20 мин')],now=NOW)
        body=render(r)[0]
        self.assertIn('работа взамен 20 мин',body)
        self.assertIn('Высвободится: 40 мин',body)

    def test_weekly_every_item_once_and_private_sources_absent_from_bank_copy(self):
        now=datetime(2026,12,4,15,tzinfo=MOSCOW)
        events=[work('today',title='Напоминание TODAY',start='16:00',end='17:00')]
        events += [work(str(i),day=7,title=f'Напоминание ITEM-{i:02d}',attendees=(OWNER,OTHER),description='Исполнитель: '+OTHER[0]) for i in range(12)]
        events += [work('private',day=7,title='Напоминание PRIVATE',source_id='icloud'),control('КОНТРОЛЬ НЕ ВСТРЕЧА')]
        r=analyze(events,now=now); r['notice_kind']='weekly'; before=deepcopy(r)
        body,html,push=render(r)
        self.assertIn('К проверке: 13',body)
        self.assertIn('ПРОВЕРИТЬ СЕГОДНЯ',body)
        for i in range(12):
            self.assertEqual(body.count(f'ITEM-{i:02d}'),1)
            self.assertEqual(html.count(f'ITEM-{i:02d}'),1)
        raw=wire(r); content=BytesParser(policy=default).parsebytes(raw).get_content()
        self.assertTrue(is_plain_wire(raw)); self.assertEqual(compatible_bytes(raw,recipient='brusser@mail.ru'),raw)
        self.assertIn('ITEM-11',content); self.assertIn(OTHER[0],content)
        self.assertNotIn('PRIVATE',content); self.assertNotIn('Высвободится',content)
        self.assertEqual(r,before); self.assertLessEqual(len(push),1024)

    def test_empty_sections_hidden_without_treating_missing_sources_as_empty(self):
        r=analyze([],now=NOW,complete=False); r['notice_kind']='weekly'
        body,html,_=render(r)
        self.assertIn('не полностью',body)
        self.assertNotIn('Записей для проверки нет',body)
        self.assertNotIn('ПРОВЕРИТЬ СЕГОДНЯ',body); self.assertNotIn('<h2',html)
        r=analyze([work(day=7,title='Напоминание без исполнителя')],now=NOW); r['notice_kind']='weekly'
        body=render(r)[0]
        self.assertNotIn('ПРОВЕРИТЬ СЕГОДНЯ',body)
        self.assertIn('Ответственный: не указан достоверно',body)

    def test_zero_and_incomplete_remain_distinct(self):
        self.assertEqual(render(analyze([],now=NOW)),('','',''))
        body,html,push=render(analyze([],now=NOW,complete=False))
        self.assertIn('не подтверждено',body)
        self.assertNotIn('ЧТО ИЗМЕНИТЬ',body)
        self.assertNotIn('за 7 дней 0',body+html+push)
