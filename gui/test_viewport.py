import tkinter as tk
import unittest
from PIL import Image
from viewport import Viewport, anchored, bounded, visible, edge_speed, STEP
from annotation_geometry import ViewTransform


class ViewportTests(unittest.TestCase):
    def test_bounds_and_anchor(self):
        for size in [(6000,4000), (4000,6000), (12,8)]:
            area = (560,360)
            fit = ViewTransform.fit(*size, *area)
            self.assertLessEqual(fit.scale, 1)
            anchor = (279,181)
            point = fit.image(anchor)
            v = anchored(size, area, fit.scale*STEP, point, anchor)
            for a,b in zip(v.canvas(point), anchor):
                self.assertAlmostEqual(a,b)
            self.assertEqual(anchored(size, area, v.scale/STEP, point, anchor), fit)
            self.assertEqual(bounded(size, area, 50, 0, 0).scale, 4)
            self.assertEqual(visible(fit, size, area), (0,0,*size))
        self.assertEqual(edge_speed(0, 100), -edge_speed(100, 100))
        self.assertEqual(edge_speed(50, 100), 0)

    def test_native_canvas_drag_reset_and_resize(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry('600x480')
        v = Viewport(root)
        v.load(Image.new('RGB', (3000,2000)))
        root.update()
        c = v.canvas
        for delta in (60,60):
            c.event_generate('<MouseWheel>', delta=delta, x=300, y=200)
        self.assertAlmostEqual(v.view.scale, v.fit.scale*STEP)
        v.zoom(100)
        root.update()
        self.assertEqual(v.photo.width(), c.winfo_width())
        for button in (2,3):
            x = v.view.x
            c.event_generate(f'<ButtonPress-{button}>', x=250, y=160, time=100)
            c.event_generate(f'<B{button}-Motion>', x=270, y=160)
            c.event_generate(f'<ButtonRelease-{button}>', x=270, y=160, time=150)
            self.assertEqual(v.view.x, x+20)
            self.assertIsNone(c.grab_current())
        center = v.view.image((300, v.area[1]/2))
        root.geometry('700x520')
        root.update()
        self.assertEqual(v.view.image((350,v.area[1]/2)), center)
        for stamp in (1000,1100):
            c.event_generate('<ButtonPress-3>', x=240, y=180, time=stamp)
            c.event_generate('<ButtonRelease-3>', x=240, y=180, time=stamp+20)
        root.update()
        self.assertEqual(v.view, v.fit)
        self.assertEqual(len(v.map.find_withtag('region')), 2)
