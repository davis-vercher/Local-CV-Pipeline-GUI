"""Image-space rectangle math; independent of Tk and persistence."""
from dataclasses import dataclass
import math


HANDLES = ('nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w')


def rectangle(start, end, width, height):
    x1, x2 = sorted((max(0., min(width, start[0])), max(0., min(width, end[0]))))
    y1, y2 = sorted((max(0., min(height, start[1])), max(0., min(height, end[1]))))
    return x1, y1, x2, y2


def validate_rectangle(box, width, height):
    if len(box) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in box):
        raise ValueError('A box needs four finite coordinates.')
    x1, y1, x2, y2 = box
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height and
            x2 - x1 >= 1 - 1e-8 and y2 - y1 >= 1 - 1e-8):
        raise ValueError('Boxes must stay inside the image and span at least one image pixel.')


def move_rectangle(box, dx, dy, width, height):
    x1, y1, x2, y2 = box
    dx = max(-x1, min(width - x2, dx))
    dy = max(-y1, min(height - y2, dy))
    return x1 + dx, y1 + dy, x2 + dx, y2 + dy


def resize_rectangle(box, handle, point, width, height):
    x1, y1, x2, y2 = box
    if 'w' in handle: x1 = point[0]
    if 'e' in handle: x2 = point[0]
    if 'n' in handle: y1 = point[1]
    if 's' in handle: y2 = point[1]
    return rectangle((x1, y1), (x2, y2), width, height)


def handle_points(box):
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    return dict(zip(HANDLES, ((x1,y1), (cx,y1), (x2,y1), (x2,cy),
                              (x2,y2), (cx,y2), (x1,y2), (x1,cy))))


@dataclass(frozen=True)
class ViewTransform:
    scale: float
    x: float
    y: float

    @classmethod
    def fit(cls, width, height, canvas_width, canvas_height):
        scale = max(.000001, min(1, max(1, canvas_width) / width, max(1, canvas_height) / height))
        return cls(scale, (canvas_width - width * scale) / 2, (canvas_height - height * scale) / 2)

    def canvas(self, point):
        return self.x + point[0] * self.scale, self.y + point[1] * self.scale

    def image(self, point):
        return (point[0] - self.x) / self.scale, (point[1] - self.y) / self.scale

    def handle_at(self, box, point, radius=8):
        hits = [(math.dist(self.canvas(p), point), index, name)
                for index, (name, p) in enumerate(handle_points(box).items())]
        distance, _, name = min(hits)
        return name if distance <= radius else None
