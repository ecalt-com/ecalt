"""Visual Intelligence Layer — Phase 2: typed recipe schemas for the first
10 native visual patterns (spec section 10-12).

These are pure data contracts: "generate instructions, not pixels" (spec
section 1). No renderer lives here — rendering is frontend work, documented
in plans/visual-intelligence/frontend-changes.md rather than implemented
directly, per standing project convention. A recipe is only ever allowed to
become part of a VLO after it validates against its pattern's schema here.
"""
import math

from pydantic import BaseModel, Field, field_validator, model_validator
from typing import List, Literal, Optional

# ── shared building blocks ──────────────────────────────────────────────────


class Connection(BaseModel):
    from_: str = Field(..., alias="from")
    to: str

    model_config = {"populate_by_name": True}


# ── the 10 patterns ─────────────────────────────────────────────────────────


class ProcessFlowNode(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    role: Literal["input", "process", "output"]


class ProcessFlowRecipe(BaseModel):
    pattern: Literal["process_flow"] = "process_flow"
    title: str
    nodes: List[ProcessFlowNode] = Field(..., min_length=2, max_length=12)
    connections: List[Connection]
    progressiveReveal: bool = True


class CycleNode(BaseModel):
    id: str
    label: str = Field(..., max_length=60)


class CycleRecipe(BaseModel):
    pattern: Literal["cycle"] = "cycle"
    title: str
    nodes: List[CycleNode] = Field(..., min_length=3, max_length=8)
    connections: List[Connection]
    progressiveReveal: bool = True
    looping: bool = True


class CauseEffectNode(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    role: Literal["cause", "mechanism", "effect"]


class CauseEffectRecipe(BaseModel):
    pattern: Literal["cause_effect"] = "cause_effect"
    title: str
    nodes: List[CauseEffectNode] = Field(..., min_length=2, max_length=6)
    connections: List[Connection]


class ComparisonColumn(BaseModel):
    id: str
    label: str = Field(..., max_length=40)
    items: List[str] = Field(..., min_length=1, max_length=8)


class ComparisonRecipe(BaseModel):
    pattern: Literal["comparison"] = "comparison"
    title: str
    # Two-column default; three-way is the spec's only named extension.
    columns: List[ComparisonColumn] = Field(..., min_length=2, max_length=3)


class TimelineEvent(BaseModel):
    id: str
    label: str = Field(..., max_length=80)
    when: str  # absolute date or relative-order label ("1789", "Step 1")


class TimelineRecipe(BaseModel):
    pattern: Literal["timeline"] = "timeline"
    title: str
    events: List[TimelineEvent] = Field(..., min_length=2, max_length=12)
    progressiveReveal: bool = True


class HierarchyNode(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    parentId: Optional[str] = None


class HierarchyRecipe(BaseModel):
    pattern: Literal["hierarchy"] = "hierarchy"
    title: str
    nodes: List[HierarchyNode] = Field(..., min_length=2, max_length=20)

    @field_validator("nodes")
    @classmethod
    def _max_depth(cls, nodes: List[HierarchyNode]) -> List[HierarchyNode]:
        by_id = {n.id: n for n in nodes}

        def depth(node: HierarchyNode, seen: frozenset) -> int:
            if node.parentId is None or node.parentId not in by_id or node.id in seen:
                return 1
            return 1 + depth(by_id[node.parentId], seen | {node.id})

        for n in nodes:
            if depth(n, frozenset()) > 4:
                raise ValueError(f"hierarchy node {n.id!r} exceeds the max depth guardrail (4)")
        return nodes


class Part(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    description: Optional[str] = Field(None, max_length=200)


class PartToWholeRecipe(BaseModel):
    pattern: Literal["part_to_whole"] = "part_to_whole"
    title: str
    whole: str
    parts: List[Part] = Field(..., min_length=2, max_length=12)


class BeforeAfterState(BaseModel):
    label: str = Field(..., max_length=60)
    description: str = Field(..., max_length=300)


class BeforeAfterRecipe(BaseModel):
    pattern: Literal["before_after"] = "before_after"
    title: str
    before: BeforeAfterState
    after: BeforeAfterState


class QuantityItem(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    value: float
    unit: Optional[str] = None


class QuantityComparisonRecipe(BaseModel):
    pattern: Literal["quantity_comparison"] = "quantity_comparison"
    title: str
    items: List[QuantityItem] = Field(..., min_length=2, max_length=8)

    @field_validator("items")
    @classmethod
    def _no_negative_values(cls, items: List[QuantityItem]) -> List[QuantityItem]:
        # Negative magnitudes can't be represented as bar/area scale without
        # misleading the learner (spec section 11.9).
        if any(i.value < 0 for i in items):
            raise ValueError("quantity_comparison values must be non-negative")
        return items


class SequenceStep(BaseModel):
    id: str
    label: str = Field(..., max_length=60)
    content: str = Field(..., max_length=300)


class ProgressiveSequenceRecipe(BaseModel):
    pattern: Literal["progressive_sequence"] = "progressive_sequence"
    title: str
    steps: List[SequenceStep] = Field(..., min_length=2, max_length=8)
    autoPlay: bool = False


# ── EVE Phase 4 templates (plans/eve-visual-engine, blueprint T0 catalogue) ──
# Maths and data are checked here, not just shapes: a recipe whose steps are
# not equivalent, whose plot annotation is off its curve, or whose projectile
# numbers disagree with physics never becomes a VLO.

from app.services import visual_math as vm  # noqa: E402

_EXPR = Field(..., min_length=1, max_length=vm.MAX_LEN)


class EquationStep(BaseModel):
    expression: str = _EXPR
    explanation: str = Field(..., max_length=160)


class EquationRevealRecipe(BaseModel):
    pattern: Literal["equation_reveal"] = "equation_reveal"
    title: str
    steps: List[EquationStep] = Field(..., min_length=2, max_length=8)

    @field_validator("steps")
    @classmethod
    def _each_step_follows(cls, steps: List[EquationStep]) -> List[EquationStep]:
        exprs = [s.expression for s in steps]
        if len({"=" in e for e in exprs}) != 1:
            raise ValueError("equation_reveal steps must be all equations or all expressions")
        bad = vm.steps_equivalent(exprs)
        if bad is not None:
            raise ValueError(f"step {bad + 1} ({exprs[bad]!r}) does not follow from step {bad} ({exprs[bad - 1]!r})")
        return steps


class PlotSeries(BaseModel):
    id: str
    label: str = Field(..., max_length=40)
    kind: Literal["function", "points"]
    expression: Optional[str] = Field(None, max_length=vm.MAX_LEN)  # y = f(x), for kind=function
    points: List[List[float]] = Field(default_factory=list, max_length=50)  # [[x, y]], for kind=points

    @field_validator("points")
    @classmethod
    def _pairs(cls, points):
        if any(len(p) != 2 for p in points):
            raise ValueError("points are [x, y] pairs")
        return points


class PlotAnnotation(BaseModel):
    x: float
    y: float
    label: str = Field(..., max_length=40)
    onSeries: Optional[str] = None  # claims the point lies on this series


class PlotRecipe(BaseModel):
    pattern: Literal["plot"] = "plot"
    title: str
    xLabel: str = Field(..., max_length=40)
    yLabel: str = Field(..., max_length=40)
    xRange: List[float] = Field(..., min_length=2, max_length=2)
    yRange: Optional[List[float]] = Field(None, min_length=2, max_length=2)
    series: List[PlotSeries] = Field(..., min_length=1, max_length=4)
    annotations: List[PlotAnnotation] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def _data_checks(self):
        lo, hi = self.xRange
        if not lo < hi:
            raise ValueError("xRange must be [min, max] with min < max")
        if self.yRange and not self.yRange[0] < self.yRange[1]:
            raise ValueError("yRange must be [min, max] with min < max")
        funcs = {}
        for s in self.series:
            if s.kind == "function":
                if not s.expression:
                    raise ValueError(f"series {s.id!r}: a function needs an expression")
                node = vm.function_of_x(s.expression)
                xs = [lo + (hi - lo) * i / 40 for i in range(41)]
                if sum(vm.safe_eval(node, {"x": x}) is not None for x in xs) < 20:
                    raise ValueError(f"series {s.id!r} is undefined over most of xRange")
                funcs[s.id] = node
            else:
                if len(s.points) < 2:
                    raise ValueError(f"series {s.id!r}: needs at least 2 points")
                if any(not lo <= x <= hi for x, _ in s.points):
                    raise ValueError(f"series {s.id!r} has points outside xRange")
        ids = {s.id for s in self.series}
        for a in self.annotations:
            if not lo <= a.x <= hi:
                raise ValueError(f"annotation {a.label!r} is outside xRange")
            if a.onSeries is None:
                continue
            if a.onSeries not in ids:
                raise ValueError(f"annotation {a.label!r} names unknown series {a.onSeries!r}")
            if a.onSeries in funcs:
                y = vm.safe_eval(funcs[a.onSeries], {"x": a.x})
                if y is None or abs(y - a.y) > 1e-3 * max(1.0, abs(y)):
                    raise ValueError(f"annotation {a.label!r} ({a.x}, {a.y}) is not on {a.onSeries!r} (y={y})")
            else:
                pts = next(s.points for s in self.series if s.id == a.onSeries)
                if not any(abs(px - a.x) < 1e-9 and abs(py - a.y) < 1e-9 for px, py in pts):
                    raise ValueError(f"annotation {a.label!r} is not one of {a.onSeries!r}'s points")
        return self


class NumberLineMark(BaseModel):
    value: float
    label: Optional[str] = Field(None, max_length=30)
    style: Literal["closed", "open"] = "closed"


class NumberLineInterval(BaseModel):
    start: float  # use the line's min/max for an unbounded side
    end: float
    includeStart: bool = True
    includeEnd: bool = True
    label: Optional[str] = Field(None, max_length=30)


class NumberLineRecipe(BaseModel):
    pattern: Literal["number_line"] = "number_line"
    title: str
    min: float
    max: float
    tick: float = Field(..., gt=0)
    marks: List[NumberLineMark] = Field(default_factory=list, max_length=12)
    intervals: List[NumberLineInterval] = Field(default_factory=list, max_length=4)
    inequality: Optional[str] = Field(None, max_length=vm.MAX_LEN)  # e.g. "-1 < x <= 3"; checked against intervals

    @model_validator(mode="after")
    def _data_checks(self):
        if not self.min < self.max:
            raise ValueError("min must be below max")
        if (self.max - self.min) / self.tick > 40:
            raise ValueError("too many ticks (max 40)")
        for m in self.marks:
            if not self.min <= m.value <= self.max:
                raise ValueError(f"mark {m.value} is off the line")
        for iv in self.intervals:
            if not (self.min <= iv.start < iv.end <= self.max):
                raise ValueError(f"interval [{iv.start}, {iv.end}] is not on the line")
        if self.inequality:
            var = vm.single_variable(self.inequality)
            rel = vm.parse_relation(self.inequality)
            if "=" in rel.ops:
                raise ValueError("inequality must use < > <= >=")

            def shaded(x: float) -> bool:
                return any(
                    (iv.start < x < iv.end)
                    or (x == iv.start and iv.includeStart) or (x == iv.end and iv.includeEnd)
                    for iv in self.intervals
                )
            # Interior grid plus every endpoint (inclusion matters there). The
            # line's own ends stand for "continues", so they are not tested.
            probes = {self.min + (self.max - self.min) * i / 200 for i in range(1, 200)}
            probes |= {v for iv in self.intervals for v in (iv.start, iv.end)}
            probes = {x for x in probes if self.min < x < self.max}
            for x in sorted(probes):
                holds = vm.relation_holds(rel, x, var)
                if holds is not None and holds != shaded(x):
                    raise ValueError(f"shading disagrees with {self.inequality!r} at {var} = {x:g}")
        return self


class ScaleItem(BaseModel):
    id: str
    label: str = Field(..., max_length=40)
    value: float = Field(..., gt=0)


class ScaleCompareRecipe(BaseModel):
    pattern: Literal["scale_compare"] = "scale_compare"
    title: str
    unit: str = Field(..., max_length=20)  # one unit for every item
    items: List[ScaleItem] = Field(..., min_length=2, max_length=6)
    logScale: bool = False

    @model_validator(mode="after")
    def _honest_scale(self):
        values = [i.value for i in self.items]
        # Over three orders of magnitude a linear scale hides the small items.
        if max(values) / min(values) > 1000 and not self.logScale:
            raise ValueError("values span over 1000x: logScale must be true")
        return self


class TrajectoryRecipe(BaseModel):
    pattern: Literal["trajectory"] = "trajectory"
    title: str
    initialSpeed: float = Field(..., gt=0, le=1000)      # m/s
    launchAngleDeg: float = Field(..., gt=0, lt=90)
    launchHeight: float = Field(0, ge=0, le=1000)        # m
    gravity: float = Field(9.81, gt=0, le=30)            # m/s^2
    # Optional numbers the lesson states; each must match the physics (2%).
    claimedRange: Optional[float] = Field(None, gt=0)
    claimedMaxHeight: Optional[float] = Field(None, gt=0)
    claimedFlightTime: Optional[float] = Field(None, gt=0)

    def computed(self) -> dict:
        v, g, h = self.initialSpeed, self.gravity, self.launchHeight
        a = math.radians(self.launchAngleDeg)
        vx, vy = v * math.cos(a), v * math.sin(a)
        t = (vy + math.sqrt(vy * vy + 2 * g * h)) / g
        return {"range": vx * t, "maxHeight": h + vy * vy / (2 * g), "flightTime": t}

    @model_validator(mode="after")
    def _physics(self):
        c = self.computed()
        for claim, key in ((self.claimedRange, "range"), (self.claimedMaxHeight, "maxHeight"),
                           (self.claimedFlightTime, "flightTime")):
            if claim is not None and abs(claim - c[key]) > 0.02 * c[key]:
                raise ValueError(f"claimed {key} {claim:g} does not match the physics ({c[key]:.3g})")
        return self


class CutawayLayer(BaseModel):
    id: str
    label: str = Field(..., max_length=40)
    description: Optional[str] = Field(None, max_length=200)
    thickness: Optional[float] = Field(None, gt=0)


class CutawayRecipe(BaseModel):
    pattern: Literal["cutaway"] = "cutaway"
    title: str
    subject: str = Field(..., max_length=60)
    layers: List[CutawayLayer] = Field(..., min_length=2, max_length=8)  # outermost first
    thicknessUnit: Optional[str] = Field(None, max_length=10)

    @model_validator(mode="after")
    def _consistent(self):
        if len({layer.id for layer in self.layers}) != len(self.layers):
            raise ValueError("layer ids must be unique")
        # A layer may have no single thickness ("5 to 70 km"). The renderer
        # draws to scale only when every layer has one (to_scale), otherwise
        # equal bands with the known numbers as labels: never misleading.
        if any(layer.thickness is not None for layer in self.layers) and not self.thicknessUnit:
            raise ValueError("thicknesses need a thicknessUnit")
        return self

    @property
    def to_scale(self) -> bool:
        return all(layer.thickness is not None for layer in self.layers)


class MapMarker(BaseModel):
    id: str
    label: str = Field(..., max_length=40)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class MapOverlayRecipe(BaseModel):
    pattern: Literal["map_overlay"] = "map_overlay"
    title: str
    # Bounding box [west, south, east, north]; the renderer frames the map on it.
    bounds: List[float] = Field(..., min_length=4, max_length=4)
    highlightCountries: List[str] = Field(default_factory=list, max_length=20)  # ISO 3166-1 alpha-2
    markers: List[MapMarker] = Field(default_factory=list, max_length=12)

    @field_validator("highlightCountries")
    @classmethod
    def _iso(cls, codes):
        import re
        if any(not re.fullmatch(r"[A-Z]{2}", c) for c in codes):
            raise ValueError("highlightCountries are ISO 3166-1 alpha-2 codes, e.g. IN, FR")
        return codes

    @model_validator(mode="after")
    def _inside(self):
        west, south, east, north = self.bounds
        if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south < north <= 90):
            raise ValueError("bounds must be [west, south, east, north] in degrees")
        if not self.markers and not self.highlightCountries:
            raise ValueError("a map needs markers or highlighted countries")

        def lon_inside(lon):
            return west <= lon <= east if west <= east else (lon >= west or lon <= east)  # crosses 180
        for m in self.markers:
            if not (south <= m.lat <= north and lon_inside(m.lon)):
                raise ValueError(f"marker {m.label!r} is outside the map bounds")
        return self


PATTERN_SCHEMAS: dict[str, type[BaseModel]] = {
    "equation_reveal": EquationRevealRecipe,
    "plot": PlotRecipe,
    "number_line": NumberLineRecipe,
    "scale_compare": ScaleCompareRecipe,
    "trajectory": TrajectoryRecipe,
    "cutaway": CutawayRecipe,
    "map_overlay": MapOverlayRecipe,
    "process_flow": ProcessFlowRecipe,
    "cycle": CycleRecipe,
    "cause_effect": CauseEffectRecipe,
    "comparison": ComparisonRecipe,
    "timeline": TimelineRecipe,
    "hierarchy": HierarchyRecipe,
    "part_to_whole": PartToWholeRecipe,
    "before_after": BeforeAfterRecipe,
    "quantity_comparison": QuantityComparisonRecipe,
    "progressive_sequence": ProgressiveSequenceRecipe,
}


def validate_recipe(pattern: str, recipe: dict) -> BaseModel:
    """Raises KeyError for an unknown pattern, pydantic.ValidationError for
    a recipe that doesn't match its pattern's schema. Callers decide what to
    do on failure (visual_recipe_service downgrades to TEXT_ONLY)."""
    schema = PATTERN_SCHEMAS[pattern]
    return schema(**recipe)
