"""Declarative comparisons and safe vector export, without executable chart JSON."""

import math
from collections import defaultdict
from html import escape
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import FigureAnnotation, ResearchPublication
from markov.policy import research_access, workspace_access
from markov.research import publication_ref, publish
from markov.security import canonical_hash
from markov.studio_schemas import AnnotationCreate, FigureCreate, FigurePublish, PointSelection
from markov.tasks import scope_fields


def prepare_figure(db: Session, user_id: str, space_id: str, data: FigureCreate) -> dict[str, Any]:
    space = workspace_access(db, user_id, space_id)
    xmetric = research_access(db, user_id, data.x_metric_id, workspace_id=space.id, kind="metric")
    ymetric = research_access(db, user_id, data.y_metric_id, workspace_id=space.id, kind="metric")
    if len(set(data.result_ids)) != len(data.result_ids):
        raise Problem(422, "INVALID_FIGURE", "Select each result version only once.")
    rows, excluded, refs = [], [], [publication_ref(xmetric), publication_ref(ymetric)]
    comparison: str | None = None
    for result_id in data.result_ids:
        result = research_access(db, user_id, result_id, workspace_id=space.id, kind="result")
        spec = research_access(
            db, user_id, result.content["spec_id"], workspace_id=space.id, kind="spec"
        )
        candidate = research_access(
            db, user_id, spec.content["candidate_id"], workspace_id=space.id, kind="candidate"
        )
        refs.append(publication_ref(result))
        if not {xmetric.id, ymetric.id} <= set(spec.content["metric_ids"]):
            raise Problem(
                422, "INCOMPARABLE_RESULTS", "Results must use the exact selected metric versions."
            )
        signature = canonical_hash(
            {
                key: spec.content[key]
                for key in (
                    "problem_id",
                    "contract_id",
                    "environment",
                    "parameters",
                    "checkpoint_id",
                )
            }
        )
        if comparison and signature != comparison:
            raise Problem(
                422,
                "INCOMPARABLE_RESULTS",
                "Problem, contract, code, environment and numerical parameters must match; compare heterogeneous studies in separate figures.",
            )
        comparison = signature
        content = result.content
        x, y = content["metrics"].get(xmetric.id), content["metrics"].get(ymetric.id)
        reason = None
        if content["execution_status"] != "completed":
            reason = "execution_not_completed"
        elif content["parse_status"] != "parsed":
            reason = "missing_or_unparsed_output"
        elif content["validity_status"] == "invalid":
            reason = "invalid_result"
        elif content["validity_status"] != "valid" and not data.include_unreviewed:
            reason = "validity_unconfirmed"
        elif x is None or y is None:
            reason = "missing_metric"
        elif (data.x_scale == "log" and x <= 0) or (data.y_scale == "log" and y <= 0):
            reason = "nonpositive_log_value"
        row = {
            "result_id": result.id,
            "run_id": content["run_id"],
            "attempt_id": content["attempt_id"],
            "spec_id": spec.id,
            "candidate_id": candidate.id,
            "label": candidate.title,
            "series": candidate.content["method"],
            "x": x,
            "y": y,
            "origin": content["origin"],
            "validity_status": content["validity_status"],
        }
        if not reason and any(row[f.field] != f.value for f in data.filters):
            reason = "explicit_filter"
        if reason:
            excluded.append({"result_id": result.id, "run_id": content["run_id"], "reason": reason})
        else:
            rows.append(row)
    definition = data.model_dump(exclude={"manifest_sha256", "previous_id", "key", "title"})
    content = {
        "type": "figure",
        "definition": definition,
        "rows": rows,
        "excluded": excluded,
        "x_axis": {"title": xmetric.title, **xmetric.content},
        "y_axis": {"title": ymetric.title, **ymetric.content},
        "comparison_sha256": comparison,
        "aggregation": "none; individual run attempts",
        "uncertainty": "not estimated; no confidence intervals",
        "downsampling": "none",
        "interpolation": "straight segments within method" if data.chart == "line" else "none",
    }
    manifest = {
        "title": data.title,
        "key": data.key,
        "previous_id": data.previous_id,
        "content": content,
        "input_refs": refs,
    }
    return {"manifest": manifest, "manifest_sha256": canonical_hash(manifest)}


def publish_figure(
    db: Session, user_id: str, space_id: str, data: FigurePublish
) -> ResearchPublication:
    prepared = prepare_figure(db, user_id, space_id, data)
    if prepared["manifest_sha256"] != data.manifest_sha256:
        raise conflict("Inspect a fresh figure preview before publishing its exact definition.")
    space = workspace_access(db, user_id, space_id)
    manifest = prepared["manifest"]
    return publish(
        db,
        space,
        user_id,
        kind="figure",
        key=data.key,
        title=data.title,
        content=manifest["content"],
        refs=manifest["input_refs"],
        previous_id=data.previous_id,
    )


def annotate(
    db: Session, user_id: str, figure_id: str, data: AnnotationCreate, key: str
) -> FigureAnnotation:
    figure = research_access(db, user_id, figure_id, kind="figure")
    space = workspace_access(db, user_id, figure.workspace_id)
    rows = figure.content["rows"]
    selection = data.selection.model_dump()
    if isinstance(data.selection, PointSelection):
        available = {row["result_id"] for row in rows}
        if not set(data.selection.result_ids) <= available:
            raise Problem(
                422,
                "INVALID_SELECTION",
                "Selected points must belong to this exact published figure.",
            )
    else:
        selection["result_ids"] = [
            row["result_id"]
            for row in rows
            if data.selection.x_min <= row["x"] <= data.selection.x_max
            and data.selection.y_min <= row["y"] <= data.selection.y_max
            and all(row[filter.field] == filter.value for filter in data.selection.filters)
        ]
    selection["coordinate_system"] = {
        key: figure.content["definition"][key]
        for key in (
            "x_metric_id",
            "y_metric_id",
            "x_scale",
            "y_scale",
            "filters",
        )
    }
    digest = canonical_hash({"figure_id": figure.id, "body": data.body, "selection": selection})
    existing = db.scalar(
        select(FigureAnnotation).where(
            FigureAnnotation.author_id == user_id, FigureAnnotation.idempotency_key == key
        )
    )
    if existing:
        if existing.payload_sha256 != digest:
            raise conflict("This annotation key already names a different selection or comment.")
        return existing
    annotation = persist(
        db,
        FigureAnnotation(
            **scope_fields(space),
            figure_id=figure.id,
            author_id=user_id,
            body=data.body,
            selection=selection,
            idempotency_key=key,
            payload_sha256=digest,
        ),
    )
    emit(
        db,
        space,
        "research.figure.annotated",
        "Annotated a published figure",
        user_id,
        refs={"figure_id": figure.id, "annotation_id": annotation.id},
    )
    return annotation


def svg_export(figure: ResearchPublication) -> str:
    """Only escaped text and server-generated geometric primitives enter this SVG."""
    content = figure.content
    rows = content["rows"]
    definition = content["definition"]
    xlog, ylog = definition["x_scale"] == "log", definition["y_scale"] == "log"
    points = [
        (
            row,
            math.log10(row["x"]) if xlog else row["x"],
            math.log10(row["y"]) if ylog else row["y"],
        )
        for row in rows
    ]
    xs, ys = [p[1] for p in points], [p[2] for p in points]
    xmin, xmax = (min(xs), max(xs)) if xs else (0, 1)
    ymin, ymax = (min(ys), max(ys)) if ys else (0, 1)
    if xmin == xmax:
        delta = max(abs(xmin) * 0.05, 0.5)
        xmin, xmax = xmin - delta, xmax + delta
        if not math.isfinite(xmin):
            xmin = min(xs)
        if not math.isfinite(xmax):
            xmax = max(xs)
    if ymin == ymax:
        delta = max(abs(ymin) * 0.05, 0.5)
        ymin, ymax = ymin - delta, ymax + delta
        if not math.isfinite(ymin):
            ymin = min(ys)
        if not math.isfinite(ymax):
            ymax = max(ys)

    def xpixel(value: float) -> float:
        scale = max(abs(xmin), abs(xmax)) or 1
        span = xmax / scale - xmin / scale
        return 95 + ((value / scale - xmin / scale) / span if span else 0.5) * 650

    def ypixel(value: float) -> float:
        scale = max(abs(ymin), abs(ymax)) or 1
        span = ymax / scale - ymin / scale
        return 390 - ((value / scale - ymin / scale) / span if span else 0.5) * 300

    def text(x: float, y: float, value: str, **attrs: str) -> str:
        properties = " ".join(f'{key}="{escape(val, quote=True)}"' for key, val in attrs.items())
        return f'<text x="{x:.2f}" y="{y:.2f}" {properties}>{escape(value)}</text>'

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="840" height="500" viewBox="0 0 840 500" role="img">',
        f"<title>{escape(figure.title)}</title>",
        f"<desc>Immutable figure {figure.id}; {len(rows)} points; {len(content['excluded'])} excluded. No statistical uncertainty estimated.</desc>",
        '<rect width="840" height="500" fill="white"/><g font-family="sans-serif" font-size="12" fill="#25324a">',
        text(50, 30, figure.title),
        '<path d="M95 80V390H755" fill="none" stroke="#25324a"/>',
    ]
    for index in range(5):
        fraction = index / 4
        xv, yv = xmin * (1 - fraction) + xmax * fraction, ymin * (1 - fraction) + ymax * fraction
        xtext = f"10^{xv:.3g}" if xlog and abs(xv) > 300 else f"{10**xv if xlog else xv:.3g}"
        ytext = f"10^{yv:.3g}" if ylog and abs(yv) > 300 else f"{10**yv if ylog else yv:.3g}"
        parts.append(text(xpixel(xv), 412, xtext, **{"text-anchor": "middle"}))
        parts.append(text(85, ypixel(yv) + 4, ytext, **{"text-anchor": "end"}))
    if definition["chart"] == "line":
        groups: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for row, x, y in points:
            groups[row["series"]].append((x, y))
        for group in groups.values():
            coordinates = " ".join(f"{xpixel(x):.2f},{ypixel(y):.2f}" for x, y in sorted(group))
            parts.append(f'<polyline points="{coordinates}" fill="none" stroke="#2563a6"/>')
    for row, x, y in points:
        label = f"{row['label']}: {row['x']}, {row['y']}; result {row['result_id']}"
        parts.append(
            f'<circle cx="{xpixel(x):.2f}" cy="{ypixel(y):.2f}" r="5" fill="#2563a6"><title>{escape(label)}</title></circle>'
        )
    parts.extend(
        [
            text(
                420,
                445,
                f"{content['x_axis']['title']} [{content['x_axis']['unit']}] · {definition['x_scale']}",
                **{"text-anchor": "middle"},
            ),
            text(
                50,
                60,
                f"{content['y_axis']['title']} [{content['y_axis']['unit']}] · {definition['y_scale']}",
            ),
            text(
                20,
                475,
                f"{len(rows)} shown · {len(content['excluded'])} excluded · individual attempts · no uncertainty estimate",
            ),
            text(20, 493, f"sha256 {figure.sha256}"),
            "</g></svg>",
        ]
    )
    return "".join(parts)
