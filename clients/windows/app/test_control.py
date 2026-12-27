import unittest

from control import Controls, Target


class ControlTests(unittest.TestCase):
    a = Target(11, 21, 31, "fixture-a.exe")
    b = Target(12, 22, 32, "fixture-b.exe")

    def test_denied_change_keeps_old_target(self):
        controls = Controls()
        self.assertTrue(controls.choose(self.a, lambda _: True))
        self.assertFalse(controls.choose(self.b, lambda _: False))
        self.assertEqual(controls.target, self.a)

    def test_active_task_prevents_switch_until_stop_has_returned(self):
        controls = Controls()
        controls.choose(self.a, lambda _: True)
        controls.begin("Select the clip", lambda _: self.a)
        with self.assertRaises(RuntimeError):
            controls.choose(self.b, lambda _: True)
        controls.complete()
        self.assertTrue(controls.choose(self.b, lambda _: True))
        self.assertEqual(controls.begin("Select the clip", lambda _: self.b)[0], self.b)

    def test_reused_window_requires_review(self):
        controls = Controls()
        controls.choose(self.a, lambda _: True)
        recreated = Target(self.a.window, self.a.pid, 99, self.a.name)
        with self.assertRaisesRegex(RuntimeError, "Select the target app again"):
            controls.begin("Select the clip", lambda _: recreated)
        self.assertFalse(controls.active)

    def test_neither_an_empty_task_nor_a_second_task_starts(self):
        controls = Controls()
        controls.choose(self.a, lambda _: True)
        with self.assertRaises(RuntimeError):
            controls.begin("", lambda _: self.a)
        controls.begin("Select the clip", lambda _: self.a)
        with self.assertRaises(RuntimeError):
            controls.begin("Select another clip", lambda _: self.a)


if __name__ == "__main__":
    unittest.main()
