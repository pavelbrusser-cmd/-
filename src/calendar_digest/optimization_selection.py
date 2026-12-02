"""Analysis-only metadata; existing DigestEvent and serialized contracts stay intact."""

from dataclasses import asdict, dataclass

from .selection import DigestEvent, _group_resources, _iter_grouped_series, _values


@dataclass(frozen=True)
class AnalysisEvent(DigestEvent):
    priority: int = 0
    transparency: str = "OPAQUE"
    organizer: str = ""
    analysis_categories: tuple[str, ...] = ()


def metadata(resources):
    result = {}
    for key, series in _iter_grouped_series(_group_resources(resources)):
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
            components[rid] = values
        result[key] = components
    return result


def enrich(event, index):
    components = index[(event.source_id, event.calendar_id, event.uid)]
    values = {**components.get(None, {}), **components.get(event.recurrence_id, {})}
    return AnalysisEvent(**asdict(event), **values)
