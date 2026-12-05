import time
import unittest

import fixtures  # noqa: F401  (puts the repo on sys.path)
from nizam import chip


def agent(root, name=None, pinned=False):
    return {"root": root, "display_name": name or root.strip("/"), "pinned": pinned}


NOW = time.time()
DAY = 86400


def session(sid, root, bucket, label="", ago="2m", starred=False, at=NOW):
    return {"id": sid, "agent": root, "bucket": bucket, "label": label or bucket, "ago": ago,
            "title": sid, "starred": starred, "last_activity": at}


def followup(fid, root, due="upcoming", at=0.0, in_session=False):
    return {"id": fid, "agent": root, "title": fid, "due": due, "at": at, "when": "Mon", "in_session": in_session}


def routine(rid, root, failing=False, attention=None, status="failed"):
    return {"id": "r:" + rid, "agent": root, "name": rid, "failing": failing, "attention": attention, "status": status}


def snap(agents, sessions=(), followups=(), routines=(), order=(), groups=(), group=None):
    return {"agents": list(agents), "sessions": list(sessions), "followups": list(followups),
            "routines": list(routines), "agent_order": list(order), "groups": list(groups),
            "prefs": {"chip_group": group} if group else {}}


class Agents(unittest.TestCase):
    def test_keeps_the_board_order_not_urgency(self):
        s = snap([agent("/a"), agent("/b"), agent("/c", pinned=True)],
                 [session("1", "/a", "working"), session("2", "/b", "needs"), session("3", "/c", "closed")],
                 order=["/a", "/b"])
        self.assertEqual([a["root"] for a in chip.agents(s)], ["/c", "/a", "/b"])

    def test_state_is_the_most_pressing_session(self):
        s = snap([agent("/a")], [session("1", "/a", "working"), session("2", "/a", "needs", "Permission", "4m")])
        a = chip.agents(s)[0]
        self.assertEqual((a["state"], a["status"]), ("needs", "Permission · 4m"))

    def test_your_turn_counts_the_sessions_waiting_only_when_more_than_one(self):
        one = snap([agent("/a")], [session("1", "/a", "inbox", ago="14m")])
        three = snap([agent("/a")], [session(str(i), "/a", "inbox", ago=f"{14 + i}m") for i in range(3)]
                     + [session("x", "/a", "closed")])
        self.assertEqual(chip.agents(one)[0]["status"], "Your turn · 14m")
        self.assertEqual(chip.agents(three)[0]["status"], "Your turn (3) · 14m")

    def test_a_broken_routine_counts_as_needing_you(self):
        s = snap([agent("/a")], [session("1", "/a", "working")], routines=[routine("x", "/a", failing=True, status="timed_out")])
        self.assertEqual((chip.agents(s)[0]["state"], chip.agents(s)[0]["status"]), ("needs", "Routine timed out"))

    def test_quiet_agents_drop_out_unless_pinned_or_something_is_due(self):
        s = snap([agent("/idle"), agent("/pinned", pinned=True), agent("/due")],
                 [session(r, r, "closed") for r in ("/idle", "/pinned", "/due")], [followup("f", "/due", "today")])
        got = {a["root"]: a for a in chip.agents(s)}
        self.assertNotIn("/idle", got)
        self.assertEqual((got["/pinned"]["compact"], got["/pinned"]["due"]), (True, 0))
        self.assertEqual((got["/due"]["compact"], got["/due"]["due"]), (True, 1))

    def test_a_follow_up_already_started_is_not_due(self):
        s = snap([agent("/a")], followups=[followup("f", "/a", "today", in_session=True)])
        self.assertEqual(chip.agents(s), [])

    def test_initials(self):
        self.assertEqual(chip.initials("Noory backend"), "NB")
        self.assertEqual(chip.initials("growth"), "GR")
        self.assertEqual(chip.initials("books-curator"), "BC")
        self.assertEqual(chip.initials("NooryBackend"), "NB")
        self.assertEqual(chip.initials("NooryRNClient"), "NR")
        self.assertEqual(chip.initials("the-genius · mini"), "TG")

    def test_initials_never_repeat_and_the_first_in_board_order_keeps_its_own(self):
        s = snap([agent("/i", "Noory infrastructure"), agent("/n", "nizam"), agent("/g", "the-genius"),
                  agent("/e", "TheGrowthEngine")], [session(r, r, "working") for r in ("/i", "/n", "/g", "/e")],
                 order=["/i", "/n", "/g", "/e"])
        self.assertEqual([a["initials"] for a in chip.agents(s)], ["NI", "NZ", "TG", "TE"])


class IdleDrawer(unittest.TestCase):
    def test_agents_quiet_for_a_while_fold_into_one_drawer_at_the_end(self):
        s = snap([agent("/old", pinned=True), agent("/stale"), agent("/fresh")],
                 [session("1", "/old", "closed", at=NOW - 3 * DAY), session("2", "/stale", "inbox", at=NOW - 3 * DAY),
                  session("3", "/fresh", "inbox", at=NOW - 3600)],
                 [followup("f", "/stale", "late"), followup("g", "/stale", "today")], order=["/old", "/stale", "/fresh"])
        got = chip.agents(s, NOW)
        self.assertEqual([a["root"] for a in got], ["/fresh", chip.DRAWER])
        drawer = got[-1]
        self.assertEqual(([m["root"] for m in drawer["members"]], drawer["name"], drawer["due"]),
                         (["/old", "/stale"], "2 idle", 2))

    def test_what_needs_you_or_is_working_never_folds_away(self):
        s = snap([agent("/a"), agent("/b"), agent("/c")],
                 [session("1", "/a", "needs", at=NOW - 5 * DAY), session("2", "/b", "working", at=NOW - 5 * DAY)],
                 routines=[routine("x", "/c", failing=True)])
        self.assertEqual([a["root"] for a in chip.agents(s, NOW)], ["/a", "/b", "/c"])

    def test_hovering_the_drawer_lists_its_agents(self):
        s = snap([agent("/a", "Chatla App"), agent("/b", pinned=True)],
                 [session("1", "/a", "inbox", at=NOW - 3 * DAY)], [followup("f", "/a", "late")])
        got = chip.rows(s, chip.DRAWER)
        self.assertEqual([(r["agent"], r["title"], r["sub"]) for r in got],
                         [("/b", "b", "No recent sessions"), ("/a", "Chatla App", "Your turn · 3d · 1 due")])


class Groups(unittest.TestCase):
    GROUPS = [{"name": "Noory", "agents": ["/n1", "/n2"]}, {"name": "Entaliq", "agents": ["/e1", "/e2"]}]

    def board(self, group=None):
        return snap([agent(r) for r in ("/n1", "/n2", "/e1", "/e2", "/x")],
                    [session("1", "/n1", "working"), session("2", "/n2", "inbox", at=NOW - 3 * DAY),
                     session("3", "/e1", "needs", "Permission", "4m"), session("4", "/e2", "inbox", at=NOW - 3 * DAY),
                     session("5", "/x", "working")],
                    [followup("f", "/e2", "late")], order=["/n1", "/n2", "/e1", "/e2", "/x"],
                    groups=self.GROUPS, group=group)

    TABS = [chip.GROUP + n for n in ("Noory", "Entaliq", "Other")]

    def test_every_group_is_a_tab_and_only_the_one_you_picked_shows_its_agents(self):
        got = chip.agents(self.board(), NOW)
        self.assertEqual([a["root"] for a in got], self.TABS + ["/n1", chip.DRAWER])
        self.assertEqual([a["active"] for a in got[:3]], [True, False, False])
        self.assertEqual([m["root"] for m in got[-1]["members"]], ["/n2"])
        got = chip.agents(self.board("Entaliq"), NOW)
        self.assertEqual([a["root"] for a in got], self.TABS + ["/e1", chip.DRAWER])
        self.assertEqual([a["active"] for a in got[:3]], [False, True, False])

    def test_a_tab_says_what_is_most_pressing_in_its_group(self):
        got = {a["name"]: a for a in chip.agents(self.board(), NOW) if a.get("group")}
        e = got["Entaliq"]
        self.assertEqual((e["state"], e["status"], e["count"], e["due"], [m["root"] for m in e["members"]]),
                         ("needs", "1 needs you", 1, 1, ["/e1", "/e2"]))
        self.assertEqual((got["Other"]["state"], got["Other"]["count"]), ("working", 1))

    def test_a_group_with_nothing_going_on_keeps_its_tab(self):
        s = snap([agent("/n1"), agent("/e1")], [session("1", "/n1", "working"), session("2", "/e1", "closed")],
                 groups=[{**self.GROUPS[0], "rest": True}, self.GROUPS[1]])
        got = chip.agents(s, NOW)
        self.assertEqual([a["root"] for a in got], [chip.GROUP + "Noory", chip.GROUP + "Entaliq", "/n1"])
        self.assertEqual((got[1]["state"], got[1]["members"], chip.rows(s, got[1]["root"])), ("quiet", [], []))

    def test_agents_in_no_group_go_to_the_group_that_takes_the_rest(self):
        groups = [self.GROUPS[0], {**self.GROUPS[1], "rest": True}]
        got = chip.agents({**self.board(), "groups": groups}, NOW)
        self.assertEqual([a["root"] for a in got], self.TABS[:2] + ["/n1", chip.DRAWER])
        self.assertEqual([m["root"] for m in got[1]["members"]], ["/e1", "/e2", "/x"])

    def test_a_group_that_is_gone_falls_back_to_the_first(self):
        self.assertEqual(chip.active_group(self.board("Deleted")), "Noory")

    def test_hovering_a_group_lists_its_agents_with_what_each_is_doing(self):
        got = chip.rows(self.board(), chip.GROUP + "Entaliq")
        self.assertEqual([(r["agent"], r["sub"]) for r in got],
                         [("/e1", "Permission · 4m"), ("/e2", "Your turn · 3d · 1 due")])

    def test_without_groups_nothing_changes(self):
        s = {**self.board(), "groups": []}
        self.assertEqual([a["root"] for a in chip.agents(s, NOW)], ["/n1", "/e1", "/x", chip.DRAWER])


class Rows(unittest.TestCase):
    def test_sessions_then_broken_routines_then_due_follow_ups_only(self):
        s = snap([agent("/a")],
                 [session("1", "/a", "needs"), session("old", "/a", "done"), session("2", "/a", "inbox", starred=True)],
                 [followup("later", "/a", "upcoming", at=1), followup("due", "/a", "overdue", at=2)],
                 [routine("r", "/a", failing=True)])
        got = chip.rows(s, "/a")
        self.assertEqual([r["id"] for r in got], ["1", "2", "r:r", "due"])
        self.assertEqual(got[1]["title"], "★ 2")
        self.assertEqual([r["icon"] for r in got], ["needs", "inbox", "routine", "followup"])

    def test_closed_sessions_drop_out_unless_starred(self):
        s = snap([agent("/a")], [session("open", "/a", "inbox"), session("gone", "/a", "closed"),
                                 session("kept", "/a", "closed", starred=True)])
        self.assertEqual([r["id"] for r in chip.rows(s, "/a")], ["open", "kept"])

    def test_a_triage_card_explains_what_a_blocked_session_needs(self):
        s = snap([agent("/a")], [session("1", "/a", "needs")])
        got = chip.rows(s, "/a", {"1": {"headline": "Refund?", "needs": "Pick refund or ask why"}})[0]
        self.assertEqual((got["title"], got["sub"]), ("Refund?", "Pick refund or ask why"))

    def test_long_lists_end_with_a_way_to_the_board(self):
        s = snap([agent("/a")], [session(str(i), "/a", "inbox") for i in range(14)])
        got = chip.rows(s, "/a")
        self.assertEqual(len(got), chip.ROWS_MAX + 1)
        self.assertEqual(got[-1]["title"], "+4 more")


class Layout(unittest.TestCase):
    def seg(self, name, state="quiet"):
        return {"name": name, "state": state, "compact": state == "quiet"}

    def widths(self, agents, width):
        return [round(x1 - x0) for _, x0, x1 in chip.layout(agents, width, lambda a: 100, 46, 4, 1.0)]

    def test_quiet_agents_show_their_name_when_the_strip_has_room(self):
        self.assertEqual(self.widths([self.seg("a"), self.seg("b")], 1000), [100, 100])

    def test_quiet_agents_shrink_to_the_avatar_when_busy_agents_need_the_room(self):
        agents = [self.seg("a"), self.seg("b"), self.seg("c", "working"), self.seg("d", "working")]
        self.assertEqual(self.widths(agents, 500)[:2], [46, 46])

    def test_the_idle_drawer_keeps_its_width_when_others_shrink(self):
        agents = [self.seg("a"), {**self.seg("idle"), "drawer": True}, self.seg("c", "working"), self.seg("d", "working")]
        self.assertEqual(self.widths(agents, 500)[:2], [46, 100])

    def test_busy_agents_share_what_named_quiet_agents_leave(self):
        self.assertEqual(self.widths([self.seg("a"), self.seg("b", "working")], 400), [100, 284])

    def test_a_busy_agent_alone_on_a_wide_strip_does_not_stretch_across_it(self):
        self.assertEqual(self.widths([self.seg("a"), self.seg("b", "working")], 1000), [100, 320])


if __name__ == "__main__":
    unittest.main()


class ClearOfChip(unittest.TestCase):
    USABLE = (0, 25, 1080, 1895)            # portrait screen under a 25pt menu bar
    BOTTOM_CHIP = (10, 1858, 1060, 52)       # 10pt above the screen's bottom edge

    def test_a_filled_window_stops_above_a_chip_at_the_bottom(self):
        self.assertEqual(chip.clear_of_chip((0, 25, 1080, 1895), self.BOTTOM_CHIP, self.USABLE, 10),
                         (0, 25, 1080, 1823))

    def test_a_tile_with_a_margin_still_counts_as_reaching_the_edge(self):
        self.assertEqual(chip.clear_of_chip((8, 960, 1064, 952), self.BOTTOM_CHIP, self.USABLE, 10),
                         (8, 960, 1064, 888))

    def test_a_window_placed_over_the_chip_by_hand_stays(self):
        self.assertIsNone(chip.clear_of_chip((100, 1500, 600, 380), self.BOTTOM_CHIP, self.USABLE, 10))

    def test_a_window_clear_of_the_chip_is_left_alone(self):
        self.assertIsNone(chip.clear_of_chip((0, 25, 1080, 1823), self.BOTTOM_CHIP, self.USABLE, 10))

    def test_a_window_on_another_screen_is_left_alone(self):
        self.assertIsNone(chip.clear_of_chip((1080, 25, 1920, 1895), self.BOTTOM_CHIP, self.USABLE, 10))

    def test_a_chip_at_the_top_pushes_the_window_down(self):
        top_chip = (10, 35, 1060, 52)
        self.assertEqual(chip.clear_of_chip((0, 25, 1080, 1895), top_chip, self.USABLE, 10),
                         (0, 97, 1080, 1823))

    def test_never_squeezes_a_window_to_nothing(self):
        self.assertIsNone(chip.clear_of_chip((0, 1800, 1080, 120), self.BOTTOM_CHIP, self.USABLE, 10))
