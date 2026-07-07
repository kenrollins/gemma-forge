"""Property tests for the task graph — DAG lifecycle with dependency awareness.

These tests verify the graph's properties without any skill-specific logic:
  - Independent items all land in the QUEUED (selectable) state
  - Blocked items stay BLOCKED until dependencies resolve
  - Completing a dependency unblocks its dependents
  - Escalating a dependency cascades to dependents
  - Cycle detection prevents circular dependencies
  - Graph snapshot is always structurally valid

Note: the v5 harness runs strictly serial; item *selection* is the run
loop's job. These tests assert on node lifecycle state directly.
"""

from gemma_forge.harness.interfaces import WorkItem
from gemma_forge.harness.task_graph import NodeState, TaskGraph


def _item(
    id: str,
    title: str = "",
    category: str = "test",
    depends_on: list | None = None,
    resources: list | None = None,
) -> WorkItem:
    return WorkItem(
        id=id,
        title=title or id,
        category=category,
        depends_on=depends_on or [],
        resources=resources or [],
    )


def _ready_ids(g: TaskGraph) -> set:
    """IDs of items currently selectable — QUEUED with all deps resolved.

    Mirrors what the run loop picks up next; asserts the lifecycle state
    machine (add/mark_* transitions) without a scheduling surface.
    """
    return {nid for nid, node in g.nodes.items() if node.state == NodeState.QUEUED}


class TestGraphLifecycle:
    """Property: items land in the expected lifecycle state."""

    def test_all_independent_items_are_queued(self):
        g = TaskGraph()
        items = [_item("a"), _item("b"), _item("c")]
        g.add_items(items)
        assert _ready_ids(g) == {"a", "b", "c"}

    def test_active_items_leave_the_queued_set(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b")])
        g.mark_active("a")
        assert _ready_ids(g) == {"b"}
        assert g.nodes["a"].state == NodeState.ACTIVE


class TestDependencyResolution:
    """Property: blocked items unblock when dependencies complete."""

    def test_dependent_item_is_blocked(self):
        g = TaskGraph()
        g.add_items([_item("base"), _item("child", depends_on=["base"])])
        assert _ready_ids(g) == {"base"}
        assert g.nodes["child"].state == NodeState.BLOCKED

    def test_completing_dependency_unblocks_child(self):
        g = TaskGraph()
        g.add_items([_item("base"), _item("child", depends_on=["base"])])
        g.mark_active("base")
        g.mark_completed("base")
        assert "child" in _ready_ids(g)

    def test_chain_dependency_a_b_c(self):
        g = TaskGraph()
        g.add_items(
            [
                _item("a"),
                _item("b", depends_on=["a"]),
                _item("c", depends_on=["b"]),
            ]
        )
        # Only a is ready
        assert _ready_ids(g) == {"a"}
        g.mark_active("a")
        g.mark_completed("a")
        # Now b is ready, c still blocked
        ready_ids = _ready_ids(g)
        assert "b" in ready_ids
        assert "c" not in ready_ids
        g.mark_active("b")
        g.mark_completed("b")
        # Now c is ready
        assert "c" in _ready_ids(g)

    def test_skip_counts_as_resolved(self):
        g = TaskGraph()
        g.add_items([_item("base"), _item("child", depends_on=["base"])])
        g.mark_skipped("base")
        assert "child" in _ready_ids(g)


class TestEscalationCascade:
    """Property: escalating a dependency cascades to dependents."""

    def test_escalation_cascades_to_dependent(self):
        g = TaskGraph()
        g.add_items([_item("base"), _item("child", depends_on=["base"])])
        g.mark_active("base")
        g.mark_escalated("base", reason="time_budget")
        assert g.nodes["child"].state == NodeState.ESCALATED
        assert "dependency_failed" in g.nodes["child"].escalation_reason

    def test_escalation_cascades_through_chain(self):
        g = TaskGraph()
        g.add_items(
            [
                _item("a"),
                _item("b", depends_on=["a"]),
                _item("c", depends_on=["b"]),
            ]
        )
        g.mark_active("a")
        g.mark_escalated("a", reason="time_budget")
        assert g.nodes["b"].state == NodeState.ESCALATED
        assert g.nodes["c"].state == NodeState.ESCALATED

    def test_escalation_does_not_cascade_if_alternate_path(self):
        """If child depends on both a and b, escalating a doesn't cascade
        if b hasn't been attempted yet."""
        g = TaskGraph()
        g.add_items(
            [
                _item("a"),
                _item("b"),
                _item("child", depends_on=["a", "b"]),
            ]
        )
        g.mark_active("a")
        g.mark_escalated("a")
        # child is still blocked (b hasn't resolved), not cascaded
        assert g.nodes["child"].state == NodeState.BLOCKED


class TestCycleDetection:
    """Property: cycles are rejected."""

    def test_direct_cycle_rejected(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b")])
        g.add_dependency("a", "b")
        result = g.add_dependency("b", "a")
        assert result is False

    def test_indirect_cycle_rejected(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b"), _item("c")])
        g.add_dependency("b", "a")
        g.add_dependency("c", "b")
        result = g.add_dependency("a", "c")
        assert result is False


class TestDiscoveredDependencies:
    """Property: runtime-discovered dependencies are added correctly."""

    def test_discovered_dependency_blocks_item(self):
        g = TaskGraph()
        g.add_items([_item("base"), _item("child")])
        # Both are initially selectable
        assert _ready_ids(g) == {"base", "child"}
        # Discover dependency at runtime
        g.add_dependency("child", "base")
        assert _ready_ids(g) == {"base"}
        assert g.nodes["child"].state == NodeState.BLOCKED

    def test_failure_clustering(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b"), _item("c")])
        g.record_failure_cause("a", "aide_database_missing")
        g.record_failure_cause("b", "aide_database_missing")
        g.record_failure_cause("c", "aide_database_missing")
        clusters = g.get_discovered_dependencies()
        assert len(clusters) == 1
        assert clusters[0]["cause"] == "aide_database_missing"
        assert len(clusters[0]["items"]) == 3


class TestGraphSnapshot:
    """Property: snapshot is always structurally valid."""

    def test_snapshot_has_all_nodes(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b", depends_on=["a"])])
        snap = g.snapshot()
        assert len(snap["nodes"]) == 2
        assert len(snap["edges"]) == 1
        assert snap["edges"][0] == {"from": "a", "to": "b"}

    def test_snapshot_counts_are_consistent(self):
        g = TaskGraph()
        g.add_items([_item("a"), _item("b"), _item("c")])
        g.mark_active("a")
        g.mark_completed("a")
        g.mark_active("b")
        g.mark_escalated("b", reason="test")
        snap = g.snapshot()
        counts = snap["counts"]
        assert counts["completed"] == 1
        assert counts["escalated"] == 1
        assert counts["queued"] == 1
        total = sum(counts.values())
        assert total == 3
