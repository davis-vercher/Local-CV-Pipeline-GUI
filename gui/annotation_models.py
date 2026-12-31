"""Versioned, image-bound annotation models."""
from dataclasses import dataclass, field, asdict
import re
from uuid import uuid4

from annotation_geometry import validate_rectangle
from image_models import uuid_value, timestamp, utc_now_iso


class AnnotationError(RuntimeError):
    """Annotations are unavailable or require a deliberate recovery action."""


class AnnotationConflict(AnnotationError):
    """A save's expected image/store revision is no longer current."""


@dataclass(frozen=True)
class SourceBinding:
    sha256: str
    encoded_width: int
    encoded_height: int
    orientation: int
    width: int
    height: int
    observation: tuple

    def __post_init__(self):
        object.__setattr__(self,'observation',tuple(self.observation))

    def validate(self):
        if not re.fullmatch('[0-9a-f]{64}', self.sha256):
            raise ValueError('Invalid image fingerprint.')
        for value in (self.encoded_width, self.encoded_height, self.width, self.height):
            if type(value) is not int or value <= 0: raise ValueError('Invalid image dimensions.')
        if type(self.orientation) is not int or self.orientation not in range(1, 9):
            raise ValueError('Invalid image orientation.')
        expected = ((self.encoded_height, self.encoded_width) if self.orientation in (5,6,7,8)
                    else (self.encoded_width, self.encoded_height))
        if (self.width, self.height) != expected: raise ValueError('Image orientation/dimensions disagree.')
        if len(self.observation) != 4 or any(type(v) is not int or v < 0 for v in self.observation):
            raise ValueError('Invalid file observation.')


@dataclass(frozen=True)
class BoundingBox:
    shape_id: str
    class_id: str
    coordinates: tuple
    type: str = 'bbox'
    category: str | None = None
    confidence: float | None = None
    model: str | None = None
    batch_id: str | None = None
    adjusted: bool = False

    @property
    def ai_label(self):
        if not self.batch_id: return ''
        return ('AI original' if self.adjusted else 'AI') + f' {self.confidence:.1%}'

    def __post_init__(self):
        object.__setattr__(self,'coordinates',tuple(self.coordinates))

    @classmethod
    def create(cls, class_id, coordinates):
        return cls(str(uuid4()), class_id, tuple(coordinates))

    def validate(self, source):
        uuid_value(self.shape_id)
        uuid_value(self.class_id)
        if self.type != 'bbox': raise ValueError('Unsupported annotation type; existing data was preserved.')
        if self.batch_id is not None:
            uuid_value(self.batch_id)
            if (self.category not in ('animal','person','vehicle') or not self.model or
                    type(self.confidence) not in (int,float) or not 0 <= self.confidence <= 1):
                raise ValueError('Invalid detector provenance.')
        elif self.adjusted or any(v is not None for v in (self.model,self.confidence,self.category)):
            raise ValueError('Incomplete detector provenance.')
        validate_rectangle(self.coordinates, source.width, source.height)


@dataclass(frozen=True)
class AnnotationDocument:
    image_id: str
    source: SourceBinding
    boxes: tuple = ()
    state: str = 'not_started'
    revision: int = 0
    modified_at: str | None = None
    completed_at: str | None = None
    batch_id: str | None = None

    def __post_init__(self):
        object.__setattr__(self,'boxes',tuple(self.boxes))

    def validate(self):
        uuid_value(self.image_id)
        self.source.validate()
        if self.state not in ('not_started', 'in_progress', 'complete', 'auto_annotated', 'no_detections'):
            raise ValueError('Unknown annotation state.')
        if type(self.revision) is not int or self.revision < 0: raise ValueError('Invalid annotation revision.')
        if self.modified_at: timestamp(self.modified_at)
        if self.completed_at: timestamp(self.completed_at)
        if (self.state == 'complete') != bool(self.completed_at): raise ValueError('Completion timestamp disagrees with state.')
        if self.state in ('auto_annotated','no_detections'):
            uuid_value(self.batch_id)
            if bool(self.boxes) != (self.state == 'auto_annotated') or any(
                    b.batch_id != self.batch_id or b.adjusted for b in self.boxes):
                raise ValueError('Inconsistent automatic annotation.')
        elif self.batch_id is not None:
            raise ValueError('Only untouched results can belong to a batch.')
        ids = set()
        for box in self.boxes:
            box.validate(self.source)
            if box.shape_id in ids: raise ValueError('Duplicate box UUID.')
            ids.add(box.shape_id)


@dataclass(frozen=True)
class AnnotationClass:
    class_id: str
    name: str
    relative_path: str
    identity: tuple
    active: bool = True


@dataclass(frozen=True)
class AnnotationProgress:
    total: int = 0
    complete: int = 0
    in_progress: int = 0
    unsorted: int = 0
    outside: int = 0
    unavailable: int = 0
    available: bool = True
    error: str | None = None
    store_id: str | None = None
    generation: str | None = None
    revision: int = 0
    states: dict = field(default_factory=dict)
    box_counts: dict = field(default_factory=dict)

    @property
    def percentage(self):
        return (100 * self.complete // self.total) if self.available and self.total else 0
