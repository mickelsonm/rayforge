"""The document tree with setups, stock, parts, and operations.

The model lives in :mod:`rayforge.doceditor.tree.specs`: one
:class:`~rayforge.doceditor.tree.specs.NodeSpec` per visible row, built
from the document without touching GTK. This widget renders that list
and owns the view state the model does not decide: which rows the user
folded, what is selected, and the anchor a Shift-click extends from.

Row gestures become request signals that
:class:`~rayforge.doceditor.tree.sidebar.Sidebar` turns into undoable
commands. The tree never mutates the document itself.
"""

from __future__ import annotations

from blinker import Signal
from gi.repository import Gio, Gtk

from ...core.doc import Doc
from ...core.item import DocItem, VisibleMixin
from ...core.setup import Setup
from ...core.step import Step
from ...core.stock import StockItem
from ...core.workflow import Workflow
from ...core.workflow_registry import workflow_registry
from ...ui_gtk.shared.popover_menu import PopoverMenu
from .add_workflow_button import WorkflowBar
from .drag_drop import DragController
from .node import NodeRow, show_row_menu
from .nodes import build_rows, node_registry
from .specs import (
    NodeSpec,
    RowKey,
    fold_key,
    target_row_parts,
)
from .specs import (
    is_expanded as spec_is_expanded,
)
from .target_node import TargetNode
from .tree import TreeWidget


class DocumentTree(Gtk.Box):
    """Shows the whole document in one tree.

    Sections appear in order: stock, parts, setups, and operations.
    Sections, groups, workflows, and steps are foldable. Workflows and
    steps start unfolded; workflows are globally ordered, while parts
    and stock are document-global.
    """

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.selection_changed = Signal()
        self.item_hovered = Signal()
        self.add_requested = Signal()
        self.rename_requested = Signal()
        self.visibility_toggled = Signal()
        self.visibility_toggle_requested = Signal()
        self.workflow_requested = Signal()
        self.workflow_enabled_toggled = Signal()
        self.workflow_settings_requested = Signal()
        self.workflow_step_add_requested = Signal()
        self.workflow_delete_requested = Signal()
        self.step_settings_requested = Signal()
        self.step_enabled_toggled = Signal()
        self.step_delete_requested = Signal()
        self.step_targets_changed = Signal()
        self.step_move_requested = Signal()
        self.content_reorder_requested = Signal()
        self.target_move_requested = Signal()
        self.workflow_reorder_requested = Signal()
        self.target_assignment_requested = Signal()
        self.stock_settings_requested = Signal()
        self.stock_enabled_toggled = Signal()
        self.active_setup_requested = Signal()
        self.target_delete_requested = Signal()
        self.setup_settings_requested = Signal()
        self.setup_delete_requested = Signal()

        self._doc: Doc | None = None
        #: The fold decisions the user made explicitly. A uid that is not
        #: here follows the default its row kind declares.
        self._expanded: dict[str, bool] = {}
        self._selected: set[str] = set()
        self._selected_keys: set[RowKey] = set()
        self._anchor: RowKey | None = None
        self._tree = TreeWidget()
        self._drag = DragController(self)
        self._drag.install_target(self._tree)
        self._bar = WorkflowBar()
        self._bar.workflow_requested.connect(self._on_workflow_requested)
        self.append(self._tree)
        self._install_visibility_shortcut()

    # ── Collaborator access ───────────────────────────────────────

    @property
    def doc(self) -> Doc | None:
        return self._doc

    @property
    def tree_widget(self) -> TreeWidget:
        return self._tree

    @property
    def drag(self) -> DragController:
        """The drag-and-drop wiring, for tests and for row classes."""
        return self._drag

    @property
    def workflow_bar(self) -> WorkflowBar:
        """The workflow quick-add bar below the tree."""
        return self._bar

    # ── Visibility shortcut ───────────────────────────────────────

    def _install_visibility_shortcut(self):
        """Binds Space to toggling the selected items' visibility.

        The controller's local scope keeps the shortcut inside the tree,
        so Space still pans the canvas when the canvas has focus.
        """
        self._visibility_action = Gio.SimpleAction.new(
            "toggle-visibility", None
        )
        self._visibility_action.set_enabled(False)
        self._visibility_action.connect("activate", self._on_visibility_action)
        actions = Gio.SimpleActionGroup()
        actions.add_action(self._visibility_action)
        self.insert_action_group("tree", actions)

        controller = Gtk.ShortcutController()
        controller.set_scope(Gtk.ShortcutScope.LOCAL)
        controller.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("space"),
                Gtk.NamedAction.new("tree.toggle-visibility"),
            )
        )
        self.add_controller(controller)

    def _on_visibility_action(self, action, param):
        items = self._selected_visibility_items()
        if not items:
            return
        visible = not any(item.visible for item in items)
        self.visibility_toggle_requested.send(
            self, items=items, visible=visible
        )

    # ── Document lifecycle ────────────────────────────────────────

    def set_doc(self, doc: Doc | None):
        if self._doc is doc:
            return
        if self._doc is not None:
            self._disconnect(self._doc)
        self._doc = doc
        if doc is not None:
            self._connect(doc)
        self._selected.clear()
        self._selected_keys.clear()
        self._anchor = None
        self.refresh()

    def do_destroy(self):
        if self._doc is not None:
            self._disconnect(self._doc)
            self._doc = None

    def _connect(self, doc: Doc):
        doc.descendant_added.connect(self._on_doc_changed)
        doc.descendant_removed.connect(self._on_doc_changed)
        doc.descendant_updated.connect(self._on_doc_changed)
        doc.descendant_renamed.connect(self._on_doc_changed)
        doc.updated.connect(self._on_doc_changed)

    def _disconnect(self, doc: Doc):
        doc.descendant_added.disconnect(self._on_doc_changed)
        doc.descendant_removed.disconnect(self._on_doc_changed)
        doc.descendant_updated.disconnect(self._on_doc_changed)
        doc.descendant_renamed.disconnect(self._on_doc_changed)
        doc.updated.disconnect(self._on_doc_changed)

    def _on_doc_changed(self, sender, **kwargs):
        self.refresh()

    # ── Expansion ─────────────────────────────────────────────────

    def expand(self, uid: str):
        """Expands the row with the given uid and refreshes."""
        if self._expanded.get(uid) is True:
            return
        self._expanded[uid] = True
        self.refresh()

    def expand_section(self, name: str):
        """Expands a top-level section and refreshes."""
        self.expand(name)

    def on_twisty_toggled(self, spec: NodeSpec):
        key = fold_key(spec)
        self._expanded[key] = not spec_is_expanded(
            self._expanded,
            spec,
            node_registry.expanded_default,
        )
        self.refresh()

    # ── Selection ─────────────────────────────────────────────────

    @property
    def selected_uids(self) -> set[str]:
        """The uids of the selected rows."""
        return set(self._selected)

    def selected_target_uids(self, step_uid: str) -> set[str]:
        """The uids of targets currently selected under *step_uid*."""
        uids: set[str] = set()
        for key in self._selected_keys:
            parts = target_row_parts(key)
            if parts is not None and parts[1] == step_uid:
                uids.add(parts[0])
        return uids

    def selected_target_assignments(
        self,
    ) -> tuple[list[tuple[Workflow, Step, DocItem]], bool]:
        """Resolves the current selection to target assignments on demand.

        Returns ``(assignments, target_only)`` where ``target_only`` is
        True when every selected row is a target row. Callers use that
        flag so a target selection never falls back to document deletion
        even when no removable assignment remains (for example after
        deleting a target or moving it to another step).
        """
        if not self._selected_keys or self._selected != {
            key[1] for key in self._selected_keys
        }:
            return [], False
        assignments: list[tuple[Workflow, Step, DocItem]] = []
        for key in self._selected_keys:
            parts = target_row_parts(key)
            if parts is None:
                return [], False
            assignment = self._target_assignment(parts[0], parts[1])
            if assignment is not None:
                assignments.append(assignment)
        return assignments, True

    # ── Refresh ───────────────────────────────────────────────────

    def refresh(self):
        if self._doc is None:
            self._tree.clear()
            self._update_visibility_action()
            return
        specs = build_rows(self._doc, self._expanded, self._selected)
        created = self._tree.reconcile(specs, self, tail=self._bar)
        self._drag.install(created)
        self.refresh_quick_colors()
        self._update_visibility_action()

    def _update_visibility_action(self):
        """Enables Space only while items with an eye toggle are selected."""
        self._visibility_action.set_enabled(
            bool(self._selected_visibility_items())
        )

    def _on_workflow_requested(self, bar, color: str):
        self.workflow_requested.send(self, color=color)

    def on_section_add(self, spec: NodeSpec, anchor: Gtk.Widget | None = None):
        """Reports a section's add button press."""
        if spec.section is None:
            return
        if spec.section == "operations":
            self._show_workflow_type_menu(anchor)
            return
        self.add_requested.send(self, section=spec.section)

    def _show_workflow_type_menu(self, anchor: Gtk.Widget | None):
        """Asks which workflow type the add button should create."""
        if anchor is None:
            self.add_requested.send(self, section="operations")
            return
        popup = PopoverMenu(
            items=[
                (
                    workflow_cls.TYPELABEL or workflow_cls.__name__,
                    workflow_cls,
                )
                for workflow_cls in workflow_registry.all()
            ]
        )
        popup.set_parent(anchor)
        popup.popup()
        popup.connect("closed", self._on_workflow_type_menu_closed)

    def _on_workflow_type_menu_closed(self, popup: PopoverMenu):
        workflow_cls = popup.selected_item
        if workflow_cls is None:
            return
        self.add_requested.send(
            self,
            section="operations",
            workflow_cls=workflow_cls,
        )

    def on_setup_activated(self, spec: NodeSpec):
        """Reports a setup row's active checkbox."""
        setup = self.find_setup(spec.uid)
        if setup is not None:
            self.active_setup_requested.send(self, setup=setup)

    def refresh_quick_colors(self):
        """Excludes the document's workflow colors from the quick bar."""
        if self._doc is not None:
            self._bar.set_used_colors(
                {
                    workflow.color
                    for workflow in self._doc.workflows
                    if workflow.color
                }
            )
        else:
            self._bar.set_used_colors(set())

    # ── Selection and activation ──────────────────────────────────

    def set_selected_items(self, items: list[DocItem]):
        """Highlights the given model items, expanding their ancestors."""
        self._anchor = self._anchor_key(items[0].uid) if items else None
        selected = {item.uid for item in items}
        if selected == self._selected:
            return
        self._selected = selected
        self._selected_keys.clear()
        self._apply_selection()

    def _anchor_key(self, uid: str) -> RowKey | None:
        """The row key a Shift-click should extend from for *uid*.

        The canvas selects items rather than rows, so the anchor is
        whichever row currently represents the item. A row that cannot
        join a range leaves no anchor.
        """
        row = self._tree.find_row(uid)
        if row is None or not row.spec.multi_selectable:
            return None
        return row.spec.key

    def _apply_selection(self):
        for row in self._tree.rows():
            row.set_selected(row.spec.uid in self._selected)
        self._update_visibility_action()

    def _selected_visibility_items(self) -> list[VisibleMixin]:
        """The selected items whose rows have a visibility toggle."""
        if self._doc is None:
            return []
        items: list[VisibleMixin] = []
        for row in self._tree.rows():
            if row.spec.uid not in self._selected or not row.has_eye:
                continue
            item = self.find_item(row.spec.uid)
            if isinstance(item, VisibleMixin):
                items.append(item)
        return items

    def on_row_hover(self, spec: NodeSpec, hovered: bool):
        """Reports a hovered row so the canvas can outline its item.

        A part appears once under Parts and once under every step that
        targets it, and all of those rows name the same item; the
        canvas frames the one element the item has. Only the row kinds
        that set ``hover_reporting`` call this, so an item is never
        reported from a row that does not stand for it.
        """
        item = self.find_item(spec.uid)
        self.item_hovered.send(
            self,
            item=item if hovered else None,
        )

    def _selected_specs(
        self, clicked: NodeSpec | None = None
    ) -> list[NodeSpec]:
        """The specs representing the selected items, in display order.

        Deduplicates by uid so canvas and property selection receive each
        item once. Prefers *clicked* or a visible row whose key is in
        ``_selected_keys`` over the first visible duplicate row.
        """
        rows = list(self._tree.rows())
        by_uid_selected_row: dict[str, NodeSpec] = {}
        for row in rows:
            if row.spec.key in self._selected_keys:
                by_uid_selected_row.setdefault(row.spec.uid, row.spec)
        specs: list[NodeSpec] = []
        seen: set[str] = set()
        for row in rows:
            uid = row.spec.uid
            if uid not in self._selected or uid in seen:
                continue
            seen.add(uid)
            if clicked is not None and clicked.uid == uid:
                specs.append(clicked)
                continue
            specs.append(by_uid_selected_row.get(uid, row.spec))
        return specs

    def on_row_activated(
        self,
        spec: NodeSpec,
        row: NodeRow | None = None,
        extend: bool = False,
        toggle: bool = False,
    ):
        """Updates the selection for a plain, Shift, or Ctrl click.

        Shift replaces the selection with the range from the anchor; Ctrl
        toggles a single row; Ctrl+Shift adds the range to the selection.
        """
        if not spec.selectable:
            return
        self._select(spec, extend=extend, toggle=toggle)
        self._apply_selection()
        self.selection_changed.send(self, specs=self._selected_specs(spec))

    def _select(self, spec: NodeSpec, *, extend: bool, toggle: bool) -> None:
        """Applies a plain, Shift or Ctrl click on *spec*."""
        if extend and spec.multi_selectable and self._anchor is not None:
            range_specs = self._specs_in_range(spec)
            if range_specs is not None:
                range_keys = {item.key for item in range_specs}
                range_uids = {item.uid for item in range_specs}
                if toggle:
                    self._selected_keys |= range_keys
                    self._selected |= range_uids
                else:
                    self._selected_keys = range_keys
                    self._selected = range_uids
                self._selected_keys.add(spec.key)
                self._selected.add(spec.uid)
                return
        if toggle and spec.multi_selectable:
            if spec.key in self._selected_keys:
                self._selected_keys.discard(spec.key)
                if not any(key[1] == spec.uid for key in self._selected_keys):
                    self._selected.discard(spec.uid)
            elif not self._selected_keys and spec.uid in self._selected:
                # Canvas-origin selection has no row keys yet.
                self._selected.discard(spec.uid)
            else:
                self._selected_keys.add(spec.key)
                self._selected.add(spec.uid)
        else:
            self._selected_keys = {spec.key}
            self._selected = {spec.uid}
        self._anchor = spec.key if spec.multi_selectable else None

    def _specs_in_range(self, target: NodeSpec) -> list[NodeSpec] | None:
        """The selectable specs between the anchor and *target*."""
        anchor = self._anchor
        if anchor is None:
            return None
        specs = [row.spec for row in self._tree.rows()]
        keys = [spec.key for spec in specs]
        try:
            start = keys.index(anchor)
            end = keys.index(target.key)
        except ValueError:
            return None
        if start > end:
            start, end = end, start
        return [
            spec for spec in specs[start : end + 1] if spec.multi_selectable
        ]

    def on_row_double_clicked(
        self,
        spec: NodeSpec,
        row: NodeRow | None = None,
        extend: bool = False,
        toggle: bool = False,
    ):
        self.on_row_activated(spec, row=row, extend=extend, toggle=toggle)
        target = (
            row if row is not None else self._tree.find_row_by_key(spec.key)
        )
        if target is not None:
            target.on_activate()

    def on_row_renamed(self, spec: NodeSpec, name: str):
        self.rename_requested.send(self, uid=spec.uid, name=name)

    def on_eye_toggled(self, spec: NodeSpec):
        item = self.find_item(spec.uid)
        if item is not None:
            self.visibility_toggled.send(self, item=item, on=not spec.on)

    # ── Context menus ─────────────────────────────────────────────

    def on_row_context_menu(
        self, spec: NodeSpec, row: NodeRow, x: float, y: float
    ):
        show_row_menu(row, row.menu_items(), x=x, y=y)

    # ── Model lookups ─────────────────────────────────────────────

    def find_item(self, uid: str) -> DocItem | None:
        """The document item with the given uid, if the tree is bound."""
        if self._doc is None:
            return None
        return self._doc.find_descendant_by_uid(uid)

    def find_setup(self, uid: str) -> Setup | None:
        """The setup with the given uid, if the tree is bound."""
        if self._doc is None:
            return None
        return next((s for s in self._doc.setups if s.uid == uid), None)

    def find_workflow(self, uid: str) -> Workflow | None:
        """The workflow with the given uid, if the tree is bound."""
        if self._doc is None:
            return None
        return next((w for w in self._doc.workflows if w.uid == uid), None)

    def find_step(self, uid: str) -> Step | None:
        """The step with the given uid, if the tree is bound."""
        if self._doc is None:
            return None
        for workflow in self._doc.workflows:
            for step in workflow.steps:
                if step.uid == uid:
                    return step
        return None

    def find_stock(self, uid: str) -> StockItem | None:
        """The stock item with the given uid, if the tree is bound."""
        item = self.find_item(uid)
        return item if isinstance(item, StockItem) else None

    def find_target_row(self, uid: str) -> TargetNode | None:
        """Returns the operation target row with the given uid, or None."""
        for row in self._tree.rows():
            if isinstance(row, TargetNode) and row.spec.uid == uid:
                return row
        return None

    def _target_assignment(
        self, uid: str, step_uid: str | None
    ) -> tuple[Workflow, Step, DocItem] | None:
        if self._doc is None:
            return None
        step = self.find_step(step_uid or "")
        target = self.find_item(uid)
        if step is None or target is None:
            return None
        workflow = step.workflow
        if workflow is None:
            return None
        return workflow, step, target

    def target_assignment(
        self, spec: NodeSpec
    ) -> tuple[Workflow, Step, DocItem] | None:
        """The workflow/step/target represented by one target row.

        The spec identifies the row, including the step it hangs off.
        A part can appear under several steps, so resolving by uid
        alone would pick whichever row happens to be first.
        """
        return self._target_assignment(spec.uid, spec.parent_uid)

    # ── Public helpers ────────────────────────────────────────────

    def rows(self):
        """Yields the visible node rows."""
        return self._tree.rows()

    def find_row(self, uid: str):
        """Returns the row with the given uid, or None."""
        return self._tree.find_row(uid)

    def clear_drop_markers(self):
        """Removes workflow and step drop highlights."""
        self._drag.clear_markers()

    def start_rename(self, uid: str) -> bool:
        """Starts inline renaming of the row with the given uid."""
        return self._tree.start_rename(uid)
