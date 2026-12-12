"""Short schema-5 mail/push and a complete, separately attached calculation."""
from datetime import date,timedelta
from html import escape
from .optimization_presentation_v4 import duration, interval, action_change


def visible(report, external):
    s=report['statistics']
    public={c['event_id'] for c in report['classified'] if c.get('private') is False}
    actions=[a for a in s['actions'] if not external or (not a.get('private') and a['event_id'] in public)]
    questions=[q for q in s['questions'] if not external or (not q.get('private') and
        (q['kind']=='source' or set(q.get('event_ids',[q['event_id']]))<=public))]
    return actions,questions


def html_text(lines,forward_url=None,action_rows=()):
    result=['<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><body style="font:16px/1.5 Arial;color:#252235"><main style="max-width:760px;margin:auto;padding:16px">']
    action_lines={line for row in action_rows for line in row}
    for i,line in enumerate(lines):
        if line in action_lines: continue
        tag='h1' if i==0 else 'h2' if line in {'1. Результат','2. Что изменить','3. Статистика'} else 'p'
        result.append('<'+tag+'>'+escape(line)+'</'+tag+'>')
        if line == '2. Что изменить' and action_rows:
            result.append('<table style="width:100%;border-collapse:collapse;font-size:14px"><thead><tr>')
            result += ['<th scope="col" style="text-align:left;padding:8px;background:#eee7f5">'+x+'</th>' for x in ('Действие','Эффект','Условие')]
            result.append('</tr></thead><tbody>')
            for row in action_rows:
                result.append('<tr>'+''.join('<td style="vertical-align:top;padding:8px;border-bottom:1px solid #ddd">'+escape(cell)+'</td>' for cell in row)+'</tr>')
            result.append('</tbody></table>')
    if forward_url:
        result.append('<p><a style="display:inline-block;background:#653b92;color:white;padding:12px" href="'+escape(forward_url,quote=True)+'">Отправить по почте</a> · поле «Кому» пустое</p>')
    return ''.join(result)+'</main></body></html>'


def render_plan(report, *, forward_url=None, external=False):
    from .optimization import plain
    s=report['statistics'];actions,questions=visible(report,external)
    title='График '+date.fromisoformat(report['first_day']).strftime('%d.%m')+'–'+(date.fromisoformat(report['first_day'])+timedelta(days=6)).strftime('%d.%m')+' · МСК'
    result='Чистый потенциал: завтра '+duration(s['days'][0]['net_minutes'],True)+'; 7 дней '+duration(s['net_minutes'],True)+'.'
    if not actions and s['net_minutes'] is not None: result='Рассчитанных мер экономии пока нет.'
    lines=[title,'1. Результат',result]
    if not s['sources_complete']: lines.append('Расчёт неполный. Свободное время не подтверждено; полный итог не определён.')
    elif s.get('unassessed_actions'): lines.append('Для '+str(s['unassessed_actions'])+' действий требуется оценить подготовку или занятость затронутого интервала.')
    lines.append('2. Что изменить')
    ordered=sorted(actions,key=lambda a:(a['date']!=report['first_day'],-(a['week_net_minutes'] or 0),a['date']))
    action_rows=[]
    for a in ordered[:3]:
        lines.append(plain(a['title'],85)+': '+action_change(a)+'.')
        benefit='Встреча короче на '+duration(a['nominal_minutes'])+'; свободно '+duration(a['week_net_minutes'],True)+'.'
        if a['kind']=='move': benefit='Перенос: недельная экономия 0 мин; меняется распределение нагрузки.'
        if a.get('overlap_minutes_removed',0)>0: benefit+=' Пересечение меньше на '+duration(a['overlap_minutes_removed'])+'.'
        lines.append(benefit)
        lines.append('Условие: '+plain(a['condition'],120))
        action_rows.append(lines[-3:])
    if not actions:
        working={c['event_id'] for c in report['classified'] if not c.get('private') and c['kind']=='meeting'}
        relevant=[q for q in questions if q['kind']=='source' or working.intersection(q.get('event_ids',[q['event_id']]))]
        q=next((q for q in relevant if q['kind'] in {'conflict','break','scenario','confirmation'}),next(iter(relevant),None))
        lines.append(plain(q['title'],85)+': '+plain(q['question'],135) if q else 'Изменения не предлагаются: обоснованных мер экономии не выявлено.')
    ops=report.get('operations',{})
    if ops.get('save') or ops.get('trips'):
        lines.append('Организация отдельно: Save '+str(len(ops.get('save',[])))+'; выезды завтра '+str(len(ops.get('trips',[])))+'. В экономию не включены; списки во вложении.')
    if forward_url: lines.append('Отправить по почте: '+forward_url)
    if external: lines.append('Личная занятость учтена без раскрытия подробностей.')
    lines.append('Подробный расчёт и условия — во вложении schedule-details.html.')
    lines.append('3. Статистика')
    lines.append(result)
    changed=[d['date'][5:]+': '+duration(d['net_minutes'],True) for d in s['days'] if d['net_minutes'] is None or d['net_minutes']!=0]
    lines.append('По дням: '+('; '.join(changed) if changed else 'рассчитанного прироста нет')+'.')
    windows=[w for d in s['days'] for w in d.get('changed_windows',[])]
    lines.append(('Новые/увеличенные окна: не подтверждены.' if not s['sources_complete'] else 'Новые/увеличенные окна: 30–59 мин — '+str(sum(w['minutes']<60 for w in windows))+'; ≥60 мин — '+str(sum(w['minutes']>=60 for w in windows))+'.'+(' '+interval(windows[0]['start'],windows[0]['end'])+'.' if windows else '')+(' Только проверенные интервалы.' if not s['availability_complete'] else '')))
    b,a=s['before']['total'],s['after']['total']
    # Counts of private conflicts are not exposed in the working copy.
    lines.append(('Пересечения: '+str(b['conflicts'])+' → '+str(a['conflicts'])+'; короткие перерывы: '+str(b['short_breaks'])+' → '+str(a['short_breaks'])+'. ' if not external else '')+'Окна и устранение пересечений не прибавляются к экономии.')
    lines.append('Прогноз при согласовании условий, не фактическая экономия. Календари не изменяются.')
    html=html_text([l for l in lines if not l.startswith('Отправить по почте:')],forward_url,action_rows)
    prefix=title+'\n'+result
    if not s['sources_complete']: prefix+='\nРасчёт неполный. Полный итог не определён; свободное время не подтверждено.'
    if ordered:
        a=ordered[0];prefix+='\n'+plain(a['title'],65)+': '+action_change(a)+'. Свободно '+duration(a['week_net_minutes'],True)+'.'
    else: prefix+='\nПо доступным данным сначала уточнить решения из письма.'
    tail='\nСтатистика: завтра '+duration(s['days'][0]['net_minutes'],True)+'; 7 дней '+duration(s['net_minutes'],True)+'.'
    if not actions and s['net_minutes'] is not None: tail='\nСтатистика: рассчитанных мер экономии пока нет.'
    if windows:tail+=' Новое окно '+interval(windows[0]['start'],windows[0]['end'])+'.'
    tail+=' Условия и организация — в письме. Прогноз, не фактическая экономия.'
    push=prefix[:min(600,1024-len(tail))]+tail
    return '\n'.join(lines),html,push


def details(report, *, external=False):
    if report.get('schema',0)>=6:
        from .optimization_positive_presentation import details as positive_details
        return positive_details(report, external=external)
    s=report['statistics'];actions,questions=visible(report,external)
    lines=['Подробный расчёт · '+report['first_day'],'Один сценарий на семь дней. Переносы, пересечения и окна не суммируются с экономией.']
    lines+=['Чистый потенциал: '+duration(s['net_minutes'],True),
            'В рабочие часы: '+duration(s['work_net_minutes'],True),
            'Вне рабочих часов: '+duration(s['net_minutes']-s['work_net_minutes'],True) if s['net_minutes'] is not None and s['work_net_minutes'] is not None else 'Вне рабочих часов: не определено',
            'Время распознанных рабочих встреч (объединение интервалов): '+duration(s['before']['total']['meeting_minutes'])+' → '+duration(s['after']['total']['meeting_minutes']),
            'Работа взамен: '+duration(s['after']['total']['replacement_minutes']),
            'Плотность рабочих встреч: '+str(s['before']['total']['meeting_density'])+'% → '+str(s['after']['total']['meeting_density'])+'%',
            'Перенесено между днями: '+duration(s['moved_minutes'])+'; вынесено за горизонт: '+duration(s['exported_minutes'])+' (не экономия).',
            'Охват: '+str(len(actions))+' действий; '+str(s['coverage']['working_meetings'])+' распознанных рабочих встреч. Полнота источников: '+str(s['sources_complete'])+'.',
            'Статус: предложено; принятие и фактическое изменение не подтверждены.']
    if not external:
        lines += ['Пересечения: '+str(s['before']['total']['conflicts'])+' → '+str(s['after']['total']['conflicts']),
                  'Перерывы короче 15 мин: '+str(s['before']['total']['short_breaks'])+' → '+str(s['after']['total']['short_breaks'])]
    lines += ['Перераспределение доступного времени из-за переносов (не экономия): '+d['date']+' '+duration(d['availability_delta'],True)
              for d in s.get('redistribution',[]) if d['availability_delta']]
    if not s['meeting_complete']: lines.append('Плотность и длительность встреч показывают только распознанную часть графика.')
    for a in actions:
        lines += [a['title'],action_change(a),a['reason'],a['condition'],
                  'Сокращение встречи '+duration(a['nominal_minutes'])+'; работа взамен '+duration(a['replacement_minutes'])+'; дополнительная подготовка '+duration(a['preparation_minutes'])+'; свободно '+duration(a['week_net_minutes'],True)+'.']
        for d in a['day_effects']:
            if d['net_minutes'] is None or d['net_minutes']!=0:lines.append(d['date']+': '+duration(d['net_minutes'],True))
    for d in s['days']:
        lines.append(d['date']+' · свободно '+duration(d['net_minutes'],True))
        for label,key in [('До','before_windows'),('После','windows')]:
            for low,high in [(30,60),(60,10000)]:
                ws=[w for w in d[key] if low<=w['minutes']<high]
                lines.append(label+(' 30–59' if low==30 else ' ≥60')+' мин: '+str(len(ws))+'; '+duration(sum(w['minutes'] for w in ws))+(' · только проверенные интервалы' if not d['availability_complete'] else ''))
            lines += [label+': '+interval(w['start'],w['end']) for w in d[key]]
    lines+=['Вопросы и ограничения']+[q['date']+' · '+q['title']+': '+q['question'] for q in questions]
    lines+=s['issues']
    if external: lines.append('Личная занятость учтена без раскрытия подробностей.')
    from .secretary_reports import operational_lines
    for kind in ('save','trips'):lines+=operational_lines(report,kind)
    return '\n'.join(lines),html_text(lines)


def attach_details(message, report, *, external=False):
    if report.get('schema',0)<5 or report.get('notice_kind'): return
    # Current reports show the relevant calculation beside each action. Keep
    # details available to previews/web, but do not append duplicate mail text.
    if report.get('schema',0)>=6: return
    _,html=details(report,external=external)
    if html:
        message.add_attachment(html.encode('utf-8'),maintype='text',subtype='html',filename='schedule-details.html')
