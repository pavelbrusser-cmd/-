"""Analysis-only metadata; existing DigestEvent and serialized contracts stay intact."""

from dataclasses import asdict, dataclass
from datetime import timedelta

from .selection import (
    DigestEvent, SelectionError, SelectionResult, _day_window, _distinct_events,
    _group_resources, _iter_grouped_series, _previous_masters, _select_series_day,
    _series_changes, _values,
)


@dataclass(frozen=True)
class AnalysisEvent(DigestEvent):
    priority: int = 0
    transparency: str = "OPAQUE"
    organizer: str = ""
    analysis_categories: tuple[str, ...] = ()
    description: str = ""
    attendees: tuple[tuple[str, str], ...] = ()
    scenario_replacement: bool = False  # Internal only; never read from ICS properties.


def metadata(resources):
    return {key: _component_metadata(series)
            for key, series in _iter_grouped_series(_group_resources(resources))}


def _component_metadata(series):
    components = {}
    for rid, component in series.components.items():
        event = component.event
        values = {}
        if "PRIORITY" in event:
            priority = int(event["PRIORITY"])
            if not 0 <= priority <= 9:
                raise ValueError("Некорректная явная важность события.")
            values["priority"] = priority
        if "TRANSP" in event:
            transparency = str(event["TRANSP"]).upper()
            if transparency not in {"TRANSPARENT", "OPAQUE"}:
                raise ValueError("Некорректная занятость события.")
            values["transparency"] = transparency
        if "ORGANIZER" in event:
            values["organizer"] = str(event["ORGANIZER"]).casefold()
        if "CATEGORIES" in event:
            values["analysis_categories"] = tuple(str(v) for prop in _values(event, "CATEGORIES") for v in prop.cats)
        if "DESCRIPTION" in event:
            values["description"] = str(event["DESCRIPTION"])
        if "ATTENDEE" in event:
            values["attendees"] = tuple((str(v).casefold().removeprefix("mailto:"),
                                          str(v.params.get("CN", ""))) for v in _values(event, "ATTENDEE"))
        components[rid] = values
    return components


def select_week(resources, first_day, *, previous_resources=None, series_previous_resources=None, days_count=7):
    """Keep the established day selector, parsing one series for all seven days.

    Only one parsed current series is retained at a time; historical move
    notices keep the existing coherent-history comparison and day boundaries.
    """
    try:
        if type(days_count) is not int or not 1 <= days_count <= 8:
            raise ValueError("Допустим период от одного до восьми дней.")
        days = [first_day + timedelta(days=offset) for offset in range(days_count)]
        windows = [_day_window(day) for day in days]
        groups = _group_resources(resources)
        # Identical raw groups are validated by the current-series parser below.
        # Their old interval is identical, so they cannot create a move notice.
        # Parse history only where it differs; keep remembered moves intact.
        previous_groups = _group_resources(previous_resources) if previous_resources is not None else {}
        previous = {key: _previous_masters(group).get(key)
                    for key, group in previous_groups.items()
                    if [item.data for item in group] != [item.data for item in groups.get(key, ())]}
        selected = [[] for _ in days]
        for key, series in _iter_grouped_series(groups):
            index = {key: _component_metadata(series)}
            for bucket, (start, end) in zip(selected, windows):
                bucket.extend(enrich(event, index) for event in
                              _select_series_day(series, start, end, previous.get(key)))
        return [(day, SelectionResult(_distinct_events(events),
                    _series_changes(groups, series_previous_resources, start, end)))
                for day, events, (start, end) in zip(days, selected, windows)]
    except SelectionError:
        raise
    except Exception:
        raise SelectionError("Не удалось безопасно разобрать недельное расписание.") from None


def enrich(event, index):
    components = index[(event.source_id, event.calendar_id, event.uid)]
    values = {**components.get(None, {}), **components.get(event.recurrence_id, {})}
    return AnalysisEvent(**asdict(event), **values)
