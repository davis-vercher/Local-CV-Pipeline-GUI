import math
import unittest
from annotation_geometry import (rectangle, move_rectangle, resize_rectangle,
                                 validate_rectangle, ViewTransform, handle_points)


class GeometryTests(unittest.TestCase):
    def test_drawing_directions_clamping_and_transform(self):
        for start,end in (((10,20),(90,70)),((90,70),(10,20)),((10,70),(90,20)),((90,20),(10,70))):
            self.assertEqual(rectangle(start,end,120,80),(10,20,90,70))
        self.assertEqual(rectangle((-5,90),(200,-8),120,80),(0,0,120,80))
        transform = ViewTransform.fit(6000,4000,600,600)
        self.assertEqual(transform.canvas((0,0)),(0,100))
        for point in ((0,0),(5999,3999),(125.5,80.25)):
            result = transform.image(transform.canvas(point))
            for left,right in zip(result,point): self.assertAlmostEqual(left,right)
        validate_rectangle((1,1,2,2),6000,4000)
        self.assertLess(transform.scale,3)  # One-image-pixel rectangles are valid below three screen pixels.

    def test_all_handles_crossing_and_translation(self):
        box = (10,10,30,30)
        for handle,point in handle_points(box).items():
            self.assertEqual(resize_rectangle(box,handle,point,120,80),box)
        self.assertEqual(resize_rectangle(box,'w',(40,20),120,80),(30,10,40,30))
        self.assertEqual(resize_rectangle(box,'se',(300,100),120,80),(10,10,120,80))
        self.assertEqual(move_rectangle(box,-50,100,120,80),(0,60,20,80))
        t = ViewTransform.fit(120,80,600,400)
        for handle,point in handle_points(box).items():
            self.assertEqual(t.handle_at(box,t.canvas(point)),handle)

    def test_invalid_geometry(self):
        for coords in ((0,0,0,10),(-1,0,10,10),(0,0,121,20),(1,1,1.5,5),
                       (0,0,float('nan'),20),(0,0,float('inf'),20),(False,0,20,20)):
            with self.subTest(coords=coords), self.assertRaises(ValueError): validate_rectangle(coords,120,80)
