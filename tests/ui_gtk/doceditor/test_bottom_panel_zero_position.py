"""
Zero buttons must never look actionable while they would silently do
nothing: without a known machine position they are disabled with an
explanation, unless the driver can zero without a position.
"""

from typing import Any
from unittest.mock import MagicMock

import pytest
from gi.repository import Gtk

from rayforge.machine.models.machine import Machine
from rayforge.machine.transport.transport import TransportStatus


@pytest.fixture
def zero_panel(sync_machine):
    """A BottomPanel with the widgets _update_wcs_ui touches mocked."""
    from rayforge.ui_gtk.doceditor.bottom_panel import BottomPanel

    bottom: Any = BottomPanel.__new__(BottomPanel)
    bottom.machine = sync_machine
    assert sync_machine.driver is not None
    bottom.doc = None
    bottom._sync_wcs_model = MagicMock()
    bottom._sync_pointer_alignment_btn = MagicMock()
    bottom._updating_wcs_ui = False
    bottom.wcs_list = ["G54", "G55"]
    bottom.wcs_row = MagicMock()
    bottom.wcs_row.get_selected.return_value = 0
    bottom.zero_row = MagicMock()
    bottom.position_row = MagicMock()
    bottom.wcs_group = MagicMock()
    bottom.zero_x_btn = Gtk.Button()
    bottom.zero_y_btn = Gtk.Button()
    bottom.zero_z_btn = Gtk.Button()
    bottom.zero_here_btn = Gtk.Button()
    bottom.edit_offsets_btn = MagicMock()
    bottom.update_position_menu_sensitivity = MagicMock()
    bottom.pointer_alignment_btn = None
    bottom._pointer_alignment_handler_id = 0
    return bottom


def _check_zero_availability(panel, sensitive: bool, tooltip: str):
    for button in (
        panel.zero_x_btn,
        panel.zero_y_btn,
        panel.zero_z_btn,
        panel.zero_here_btn,
    ):
        assert button.get_sensitive() is sensitive
        assert button.get_tooltip_text() == tooltip


@pytest.mark.ui
def test_position_refreshes_when_driver_connection_changes(
    zero_panel, monkeypatch
):
    machine = zero_panel.machine
    controller = machine.controller
    driver = controller.driver
    monkeypatch.setattr(
        type(machine), "is_driverless", property(lambda _: False)
    )
    monkeypatch.setattr(
        controller,
        "_scheduler",
        lambda callback, *args, **kwargs: callback(*args, **kwargs),
    )
    monkeypatch.setattr(
        "rayforge.machine.models.controller.task_mgr", MagicMock()
    )
    machine.device_state.machine_pos = (110.0, 120.0, 8.0)
    machine.set_connection_status(TransportStatus.DISCONNECTED)
    zero_panel._connect_machine_signals()
    try:
        zero_panel._update_wcs_ui()
        zero_panel.position_row.set_subtitle.assert_called_with(
            "Offline - Position Unknown"
        )

        driver.connection_status_changed.send(
            driver, status=TransportStatus.CONNECTED, message=""
        )
        assert machine.connection_status == TransportStatus.CONNECTED
        subtitle = zero_panel.position_row.set_subtitle.call_args.args[0]
        assert "X: 110.00" in subtitle
        assert "Y: 120.00" in subtitle

        driver.connection_status_changed.send(
            driver, status=TransportStatus.DISCONNECTED, message=""
        )
        assert machine.connection_status == TransportStatus.DISCONNECTED
        zero_panel.position_row.set_subtitle.assert_called_with(
            "Offline - Position Unknown"
        )
    finally:
        zero_panel._disconnect_machine_signals()


@pytest.mark.ui
def test_connection_signal_follows_active_machine(zero_panel, lite_context):
    old_machine = zero_panel.machine
    new_machine = Machine(lite_context)
    zero_panel.console = MagicMock()
    zero_panel.shop_controls = None
    zero_panel.shop_jog = None
    zero_panel._sync_jog_speed = MagicMock()
    zero_panel._update_wcs_ui = MagicMock()
    zero_panel._connect_machine_signals()
    try:
        zero_panel.set_machine(new_machine)
        zero_panel._update_wcs_ui.reset_mock()
        old_machine.connection_status_changed.send(
            old_machine, status=TransportStatus.CONNECTED, message=""
        )
        zero_panel._update_wcs_ui.assert_not_called()
        new_machine.connection_status_changed.send(
            new_machine, status=TransportStatus.CONNECTED, message=""
        )
        zero_panel._update_wcs_ui.assert_called_once()

        zero_panel.set_machine(None)
        zero_panel._update_wcs_ui.reset_mock()
        new_machine.connection_status_changed.send(
            new_machine, status=TransportStatus.DISCONNECTED, message=""
        )
        zero_panel._update_wcs_ui.assert_not_called()
    finally:
        zero_panel._disconnect_machine_signals()


@pytest.mark.ui
def test_destroy_disconnects_connection_signal(zero_panel, monkeypatch):
    machine = zero_panel.machine
    monkeypatch.setattr(
        "rayforge.ui_gtk.doceditor.bottom_panel.get_context", MagicMock()
    )
    monkeypatch.setattr(
        "rayforge.ui_gtk.doceditor.bottom_panel.bottom_panel_registry",
        MagicMock(),
    )
    zero_panel._config_handler_id = object()
    zero_panel._panel_registry_handler_id = object()
    zero_panel._update_wcs_ui = MagicMock()
    zero_panel._connect_machine_signals()
    try:
        machine.connection_status_changed.send(
            machine, status=TransportStatus.CONNECTED, message=""
        )
        zero_panel._update_wcs_ui.assert_called_once()
        zero_panel._update_wcs_ui.reset_mock()
        zero_panel._on_destroy()
        machine.connection_status_changed.send(
            machine, status=TransportStatus.DISCONNECTED, message=""
        )
        zero_panel._update_wcs_ui.assert_not_called()
    finally:
        zero_panel._disconnect_machine_signals()


@pytest.mark.ui
def test_unknown_position_disables_zero_buttons(zero_panel):
    machine = zero_panel.machine
    machine.update_wcs_offset("G54", (10.0, 20.0, 3.0))
    machine.device_state.machine_pos = (None, None, None)
    assert machine.driver.supports_positionless_zero is False

    zero_panel._update_wcs_ui()

    _check_zero_availability(
        zero_panel,
        sensitive=False,
        tooltip="Cannot set work origin: machine position is unknown.",
    )


@pytest.mark.ui
def test_known_position_keeps_zero_buttons_enabled(zero_panel):
    machine = zero_panel.machine
    machine.device_state.machine_pos = (110.0, 120.0, 8.0)

    zero_panel._update_wcs_ui()

    assert zero_panel.zero_x_btn.get_sensitive() is True
    assert zero_panel.zero_y_btn.get_sensitive() is True
    assert zero_panel.zero_here_btn.get_sensitive() is True
    assert zero_panel.zero_x_btn.get_tooltip_text() == (
        "Set current X position as 0 for active WCS"
    )
    assert zero_panel.zero_here_btn.get_tooltip_text() == (
        "Set current position as 0"
    )


@pytest.mark.ui
def test_positionless_zeroing_stays_enabled_without_position(zero_panel):
    machine = zero_panel.machine
    machine.device_state.machine_pos = (None, None, None)
    machine.driver.supports_positionless_zero = True

    zero_panel._update_wcs_ui()

    for button in (
        zero_panel.zero_x_btn,
        zero_panel.zero_y_btn,
        zero_panel.zero_z_btn,
        zero_panel.zero_here_btn,
    ):
        assert button.get_sensitive() is True
    assert zero_panel.zero_here_btn.get_tooltip_text() == (
        "Set current position as 0"
    )
    assert zero_panel.zero_x_btn.get_tooltip_text() == (
        "Set current X position as 0 for active WCS"
    )


@pytest.mark.ui
def test_shop_panel_disables_zero_without_position(sync_machine):
    from raygeo.ops.axis import Axis

    from rayforge.ui_gtk.machine.shop_mode_widget import ShopControlPanel

    panel = ShopControlPanel()
    panel.set_machine(sync_machine, None)
    sync_machine.device_state.machine_pos = (None, None, None)
    assert sync_machine.driver.supports_positionless_zero is False

    panel.refresh()

    for axis in (Axis.X, Axis.Y, Axis.Z):
        button = panel._axis_zero_btns[axis]
        assert button.get_sensitive() is False
        assert button.get_tooltip_text() == (
            "Cannot set work origin: machine position is unknown."
        )


@pytest.mark.ui
def test_shop_panel_positionless_zero_stays_enabled(sync_machine):
    from raygeo.ops.axis import Axis

    from rayforge.ui_gtk.machine.shop_mode_widget import ShopControlPanel

    panel = ShopControlPanel()
    panel.set_machine(sync_machine, None)
    sync_machine.device_state.machine_pos = (None, None, None)
    sync_machine.driver.supports_positionless_zero = True

    panel.refresh()

    for axis in (Axis.X, Axis.Y, Axis.Z):
        button = panel._axis_zero_btns[axis]
        assert button.get_sensitive() is True
        assert button.get_tooltip_text() == (
            f"Set current {axis.name} position as 0 for active WCS"
        )
