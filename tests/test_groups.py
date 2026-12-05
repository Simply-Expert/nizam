import unittest

import fixtures  # noqa: F401  (puts the repo on sys.path)
from nizam import groups

G = [{"name": "Noory", "agents": ["/a", "/b"]}, {"name": "Entaliq", "agents": ["/c"]}]


class Groups(unittest.TestCase):
    def test_an_agent_in_no_group_lands_in_other_or_in_the_group_that_takes_the_rest(self):
        self.assertEqual((groups.group_of(G, "/a"), groups.group_of(G, "/z")), ("Noory", "Other"))
        self.assertEqual(groups.names(G), ["Noory", "Entaliq", "Other"])
        rest = groups.set_rest(G, "entaliq")
        self.assertEqual((groups.group_of(rest, "/z"), groups.names(rest)), ("Entaliq", ["Noory", "Entaliq"]))
        self.assertIsNone(groups.group_of([], "/a"))

    def test_assigning_moves_the_agent_and_makes_a_new_group(self):
        got = groups.assign(G, "Personal", ["/b", "/z"])
        self.assertEqual(got, [{"name": "Noory", "agents": ["/a"]}, {"name": "Entaliq", "agents": ["/c"]},
                               {"name": "Personal", "agents": ["/b", "/z"]}])
        self.assertEqual(groups.assign(G, "noory", ["/c"])[0], {"name": "Noory", "agents": ["/a", "/b", "/c"]})
        self.assertEqual(groups.unassign(G, ["/a"])[0]["agents"], ["/b"])

    def test_order_rename_and_remove(self):
        self.assertEqual([g["name"] for g in groups.reorder(G, ["Entaliq"])], ["Entaliq", "Noory"])
        self.assertEqual([g["name"] for g in groups.rename(G, "Entaliq", "Ventures")], ["Noory", "Ventures"])
        self.assertEqual([g["name"] for g in groups.remove(G, "noory")], ["Entaliq"])

    def test_clean_drops_what_is_not_a_group(self):
        got = groups.clean([{"name": " Noory "}, {"name": "noory", "agents": ["/x"]}, {"agents": ["/y"]}, "junk",
                            {"name": "B", "agents": ["/a", 3], "rest": 1}, {"name": "C", "agents": ["/a"], "rest": True}])
        self.assertEqual(got, [{"name": "Noory", "agents": []}, {"name": "B", "agents": ["/a"], "rest": True},
                               {"name": "C", "agents": []}])
        self.assertEqual(groups.clean(None), [])


if __name__ == "__main__":
    unittest.main()
