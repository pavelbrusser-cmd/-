"""One-column, monochrome report layout with a complete plain-text version."""

from html import escape


def render_email(title, subtitle, *, summary=None, intro=(), sections=(), footer=(), forward_url=None):
    """Sections contain (heading, blocks); blocks contain (title, lines)."""
    lines = [title.upper(), subtitle]
    html = ['<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
            '<body style="margin:0;background:#fff;color:#222;font:16px/1.5 Arial,sans-serif">'
            '<main style="max-width:600px;margin:auto;padding:20px">',
            '<h1 style="font-size:20px;margin:0 0 4px">'+escape(title)+'</h1>',
            '<p style="color:#555;margin:0 0 20px">'+escape(subtitle)+'</p>']
    if summary:
        lines += ['', summary]
        html.append('<p style="font-size:24px;line-height:1.3;margin:20px 0 8px"><strong>'+escape(summary)+'</strong></p>')
    for line in intro:
        lines.append(line)
        html.append('<p style="margin:8px 0">'+escape(line)+'</p>')
    for heading, blocks in sections:
        if not blocks:
            continue
        lines += ['', '', heading.upper(), '------------------------']
        html.append('<h2 style="font-size:18px;border-bottom:1px solid #ccc;padding-bottom:8px;margin:28px 0 16px">'+escape(heading)+'</h2>')
        for name, body in blocks:
            lines.append('')
            html.append('<section style="margin:0 0 24px;overflow-wrap:anywhere">')
            if name:
                lines.append(name)
                html.append('<h3 style="font-size:16px;margin:0 0 8px">'+escape(name)+'</h3>')
            for line in body:
                lines.append(line)
                value = escape(line)
                if line.startswith('Высвободится:'):
                    value = '<strong>'+value+'</strong>'
                html.append('<p style="margin:6px 0">'+value+'</p>')
            html.append('</section>')
    if footer:
        lines += ['', *footer]
        html.extend('<p style="color:#555;margin:12px 0">'+escape(line)+'</p>' for line in footer)
    if forward_url:
        lines += ['', 'Отправить по почте: '+forward_url]
        html.append('<p style="margin-top:24px;overflow-wrap:anywhere"><a style="color:#222;text-decoration:underline" href="'+escape(forward_url, quote=True)+'">Отправить по почте</a> · поле «Кому» пустое</p>')
    html.append('</main></body></html>')
    return '\n'.join(lines), ''.join(html)
