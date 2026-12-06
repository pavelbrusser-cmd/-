"""Decision usefulness, scoped uncertainty and the immutable-report boundary."""

import json
import unittest

from calendar_digest.optimization import analyze, render
from calendar_digest.optimization_classification import classify
from calendar_digest.optimization_working_copy import render_working
from test_optimization_v2 import work as base_work, control, NOW
from calendar_digest.optimization_concise import details


def work(*args, **kwargs):
    # These scenario tests use an explicit duration and assessed preparation;
    # title-based speculative cuts are no longer part of the approved contract.
    if kwargs.get('title', '').startswith('Статус'):
        kwargs.setdefault('analysis_categories', ('meeting',))
        kwargs.setdefault('description', 'Можно сократить встречу до 45 мин без дополнительной подготовки')
    return base_work(*args, **kwargs)


class ActionPlanTests(unittest.TestCase):
    def test_explicit_conditional_saving_and_no_fake_preapproval(self):
        e=work(title="Статус проекта",recurring=True)
        r=analyze([e],now=NOW);s=r["statistics"]
        self.assertEqual((s["meeting_minutes"],s["net_minutes"]),(15,15))
        self.assertEqual(s["actions"][0]["end"],"2026-12-04T10:45:00+03:00")
        self.assertTrue(s["actions"][0]["conditional"])
        self.assertEqual(s["actions"][0]["preparation_minutes"],0)
        self.assertIsNone(s["accepted"]);self.assertIsNone(s["observed"])

    def test_unknown_personal_interval_does_not_hide_meeting_saving_or_offer_that_window(self):
        e=work(title="Статус проекта")
        private=work("p",source_id="icloud",title="Неизвестный тип",start="12:00",end="14:00")
        s=analyze([e,private],now=NOW)["statistics"]
        self.assertEqual(s["net_minutes"],15)
        self.assertFalse(s["availability_complete"])
        self.assertTrue(s["days"][3]["availability_complete"])
        for w in s["days"][0]["windows"]:
            self.assertTrue(w["end"]<="2026-12-04T11:45:00+03:00" or w["start"]>="2026-12-04T14:15:00+03:00")
        self.assertIsNone(s["after"]["total"]["window_minutes"])

    def test_missing_source_disables_all_window_claims_but_labels_scoped_effect(self):
        r=analyze([work(title="Статус проекта")],now=NOW,complete=False)
        s=r["statistics"]
        self.assertIsNone(s["net_minutes"]);self.assertEqual(s["scoped_net_minutes"],0)
        self.assertTrue(all(not d["windows"] for d in s["days"]))
        for measurement in (s["before"],s["after"]):
            self.assertTrue(all(not d["windows"] for d in measurement["days"]))
        self.assertIn("Полный итог не определён",render(r)[2])
        self.assertIn("Свободное время не подтверждено",render(r)[0])

    def test_unknown_working_record_limits_affected_day_not_other_days(self):
        unknown=work("u",day=7,analysis_categories=("meeting","control"),title="Выезд. Встреча у коллеги")
        e=work(title="Статус проекта")
        s=analyze([e,unknown],now=NOW)["statistics"]
        self.assertEqual(s["days"][0]["net_minutes"],15)
        self.assertEqual(s["days"][3]["net_minutes"],0)
        self.assertFalse(s["days"][3]["availability_complete"])
        self.assertEqual(s["net_minutes"],15)

    def test_remaining_conflict_is_a_risk_not_reason_to_erase_unrelated_saving(self):
        events=[work(title="Статус проекта",start="09:00",end="10:00"),
                work("b",start="13:00",end="14:00",priority=1),
                work("c",start="13:30",end="14:30",priority=1)]
        s=analyze(events,now=NOW)["statistics"]
        self.assertEqual(s["net_minutes"],15)
        self.assertEqual(s["after"]["total"]["conflicts"],1)
        self.assertEqual(s["days"][0]["after"]["conflicts"],1)
        self.assertTrue(any(q["kind"]=="conflict" for q in s["questions"]))

    def test_unknown_replacement_never_becomes_zero_work_or_hides_independent_action(self):
        a=work(title="Статус проекта")
        b=work("b",day=7,description="Можно заменить встречу письменным результатом")
        s=analyze([a,b],now=NOW)["statistics"]
        self.assertIsNone(s["net_minutes"]);self.assertEqual(s["scoped_net_minutes"],15)
        self.assertEqual(s["days"][0]["net_minutes"],15)
        self.assertIsNone(s["days"][3]["net_minutes"])
        self.assertEqual(len(s["actions"]),1)

    def test_fitness_travel_and_mixed_trip_are_not_shortened_as_business_meetings(self):
        fitness=work(title="Коперник фитнес",recurring=True)
        travel=work("t",title="Выезд",recurring=True)
        mixed=work("m",title="(ВЫЕЗД) Деловой завтрак",recurring=True)
        self.assertEqual(classify(fitness).kind,"personal")
        self.assertEqual(classify(travel).kind,"travel")
        self.assertEqual(classify(mixed).kind,"meeting")
        self.assertTrue(classify(mixed).offsite)
        s=analyze([fitness,travel,mixed],now=NOW)["statistics"]
        self.assertTrue(all(a["kind"]=="move" for a in s["actions"]))
        self.assertEqual(s["before"]["total"]["meeting_minutes"],60)

    def test_important_and_formal_meeting_does_not_get_generic_shortening(self):
        for e in [work(title="Статус проекта",priority=1,description=""),work(title="Совет директоров",recurring=True),
                  work(title="Статус проекта",description="Нельзя сокращать")]:
            self.assertEqual(analyze([e],now=NOW)["statistics"]["actions"],[])

    def test_action_attribution_sums_once_even_with_overlaps(self):
        a=work(title="Статус А");b=work("b",title="Статус Б",start="10:30",end="11:30")
        s=analyze([a,b],now=NOW)["statistics"]
        self.assertEqual(sum(a["week_net_minutes"] for a in s["actions"]),s["net_minutes"])
        self.assertLess(s["net_minutes"],30)

    def test_zero_saving_action_explains_conflict_benefit_without_fake_hours(self):
        a=work(title="Статус проекта",start="10:00",end="11:00")
        b=work("b",title="Важное совещание",start="10:45",end="12:00",priority=1)
        r=analyze([a,b],now=NOW)
        action=r["statistics"]["actions"][0]
        self.assertEqual(action["week_net_minutes"],0)
        self.assertEqual(action["conflicts_removed"],1)
        body=render(r)[0]
        self.assertIn("Пересечения: 1 → 0",body)
        self.assertIn("свободно 0 мин",body)

    def test_quota_max_three_total_with_tomorrow_priority(self):
        events=[work(str(i),day=d,start=f"{h:02d}:00",end=f"{h+1:02d}:00",title="Статус "+str(i))
                for i,(d,h) in enumerate([(4,9),(4,11),(4,13),(4,15),(7,9),(7,11),(8,9)])]
        actions=analyze(events,now=NOW)["statistics"]["actions"]
        self.assertEqual(sum(a["date"]=="2026-12-04" for a in actions),3)
        self.assertEqual(len(actions),3)


class PresentationTests(unittest.TestCase):
    def test_useful_push_and_all_metrics_without_noise(self):
        e=work(title="Статус проекта")
        r=analyze([e,control("СЛ. NOISE")],now=NOW,changes=["NOISE_MOVE"],significant_dates=["NOISE_BIRTHDAY"])
        body,html,push=render(r,forward_url="https://example.test/forward")
        for marker in ("NOISE","Исполнители:","Значимые даты"):
            self.assertNotIn(marker,body);self.assertNotIn(marker,html);self.assertNotIn(marker,push)
        self.assertIn("Статус проекта",push);self.assertIn("10:45",push);self.assertIn("+15 мин",push)
        self.assertLessEqual(len(push),1024)
        self.assertLess(body.index("+15 мин"),body.index("2. Что изменить"))
        attachment,attachment_html=details(r)
        for metric in ("Работа взамен","В рабочие часы","Вне рабочих часов","Плотность", "Пересечения",
                       "Перерывы", "Перенесено между", "вынесено за горизонт", "Охват", "Статус"):
            self.assertIn(metric,attachment);self.assertIn(metric,attachment_html)
        self.assertNotIn("Плотность",body)
        self.assertIn("Отправить по почте",html)
        self.assertIn("не фактическая экономия",body)

    def test_private_context_not_disclosed_in_working_copy_or_mutated(self):
        events=[work(title="Статус PUBLIC"),work("p",source_id="google",title="SECRET_TYPE",priority=1)]
        r=analyze(events,now=NOW);before=json.dumps(r,sort_keys=True)
        body,html=render_working(r)
        for v in (body,html):
            self.assertNotIn("SECRET",v);self.assertNotIn("google",v);self.assertIn("PUBLIC",v)
        self.assertEqual(before,json.dumps(r,sort_keys=True))

    def test_unknown_is_never_labelled_without_personal_occupancy(self):
        r=analyze([work(source_id="icloud",title="Неизвестно")],now=NOW)
        self.assertNotIn("без личной занятости",render(r)[0])

    def test_legacy_report_keeps_legacy_renderer(self):
        r=analyze([],now=NOW);r["schema"]=2
        self.assertIn("Главное — завтра",render(r)[0])

    def test_maximum_titles_cannot_drop_statistics_or_break_html(self):
        r=analyze([work(title="Статус <script>"+"Я"*5000)],now=NOW)
        body,html,push=render(r)
        self.assertNotIn("<script>",html);self.assertIn("&lt;script&gt;",html)
        self.assertLessEqual(len(push),1024)
        self.assertIn("Статистика",push);self.assertTrue(push.endswith("Прогноз, не фактическая экономия."))

