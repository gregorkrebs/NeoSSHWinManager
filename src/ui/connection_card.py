"""
connection_card.py – Widget representing a single connection in the list.

SFTP connections show the mount/unmount toggle and the drive letter. FTP and
FTPS connections cannot be mounted (SSHFS speaks SSH only), so their card shows
the protocol badge and the toggle turns into a "open file browser" button.
"""

from PyQt6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QPushButton, QSizePolicy, QWidget
from PyQt6.QtCore import Qt, pyqtSignal, QSize
from PyQt6.QtGui import QIcon
from src.config import Connection
from src.ui.icons import icon as svg_icon, pixmap as svg_pixmap
from src.ui.theme import accent_tone, current_accent
from src.i18n import tr
from src.ui.plain_label import PlainLabel, plain_tooltip


class ConnectionCard(QFrame):
    """A row widget displaying one SSH connection with mount/unmount toggle."""

    mount_requested = pyqtSignal(str)
    unmount_requested = pyqtSignal(str)
    info_requested = pyqtSignal(str)   # [i] button → show info/edit panel
    edit_requested = pyqtSignal(str)
    ssh_requested = pyqtSignal(str)
    open_path_requested = pyqtSignal(str)
    open_explorer_requested = pyqtSignal(str)
    context_menu_requested = pyqtSignal(str, object)

    def __init__(self, conn: Connection, mounted: bool = False, theme: str = "dark", debug_edit: bool = False, parent=None):
        super().__init__(parent)
        self._conn = conn
        self._mounted = mounted
        self._theme = theme
        self._debug_edit = debug_edit
        self._loading = False
        self._is_ftp = bool(getattr(conn, "is_ftp", False))
        # Letter the host is actually mounted on, when it differs from its
        # configured one (picked at mount time because that one was taken).
        self._mounted_letter: str | None = None
        self.setObjectName("connectionCard")
        # Increase height when groups are present
        self.setFixedHeight(68)
        self._build_ui()
        self.update_mount_state(mounted)

    def _build_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._cloud_lbl = PlainLabel()
        self._cloud_lbl.setObjectName("cloudIcon")
        self._cloud_lbl.setFixedSize(QSize(32, 32))
        self._cloud_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cloud_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cloud_lbl.mousePressEvent = self._on_cloud_clicked
        layout.addWidget(self._cloud_lbl)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        info_col.setContentsMargins(0, 0, 0, 0)

        # Row 1: Name + Tags (minimal spacing)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_row.setContentsMargins(0, 0, 0, 0)

        self._name_lbl = PlainLabel(self._conn.name)
        self._name_lbl.setObjectName("connName")
        # Let the name only take what it needs, but allow it to shrink if needed
        self._name_lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        name_row.addWidget(self._name_lbl)

        # Warning: this host's drive letter is assigned to other hosts too.
        self._letter_warn_lbl = PlainLabel()
        self._letter_warn_lbl.setObjectName("letterWarning")
        self._letter_warn_lbl.setPixmap(svg_pixmap("alert-triangle", "#f59e0b", 15))
        self._letter_warn_lbl.setFixedSize(QSize(16, 16))
        self._letter_warn_lbl.setVisible(False)
        name_row.addWidget(self._letter_warn_lbl)

        # Groups/Tags pills (directly behind name)
        self._groups_widget = self._build_groups_pills()
        if self._groups_widget:
            name_row.addWidget(self._groups_widget)
        
        name_row.addStretch() # Push both to the left
        info_col.addLayout(name_row)

        self._detail_lbl = PlainLabel()
        self._detail_lbl.setObjectName("connDetail")
        self._detail_lbl.setWordWrap(False)
        self._detail_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._update_detail_text()

        info_col.addWidget(self._detail_lbl)

        info_wrapper = QWidget()
        info_wrapper.setObjectName("cardInfoWrapper")
        info_wrapper.setLayout(info_col)
        info_wrapper.setMinimumWidth(60)
        info_wrapper.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(info_wrapper, stretch=1)

        self._drive_badge = PlainLabel(self._badge_text())
        self._drive_badge.setObjectName("driveBadge")
        self._drive_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drive_badge.setFixedSize(QSize(42, 30))
        self._drive_badge.mousePressEvent = self._on_drive_badge_clicked
        layout.addWidget(self._drive_badge)

        self._edit_btn = QPushButton()
        self._edit_btn.setObjectName("cardEditBtn")
        self._edit_btn.setFixedSize(QSize(32, 32))
        self._edit_btn.setIconSize(QSize(15, 15))
        self._edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._edit_btn.clicked.connect(lambda: self.edit_requested.emit(self._conn.id))
        layout.addWidget(self._edit_btn)

        self._ssh_btn = QPushButton()
        self._ssh_btn.setObjectName("sshBtn")
        self._ssh_btn.setFixedSize(QSize(32, 32))
        self._ssh_btn.setIconSize(QSize(16, 16))
        self._ssh_btn.setToolTip(tr("card.tooltip.ssh"))
        self._ssh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ssh_btn.clicked.connect(lambda: self.ssh_requested.emit(self._conn.id))
        layout.addWidget(self._ssh_btn)
        # No SSH terminal for FTP/FTPS hosts. Only after addWidget(): shown
        # without a parent, the button would flash up as a window of its own.
        self._ssh_btn.setVisible(not self._is_ftp)

        self._mount_btn = QPushButton()
        self._mount_btn.setObjectName("mountBtn")
        self._mount_btn.setFixedSize(QSize(32, 32))
        self._mount_btn.setIconSize(QSize(16, 16))
        self._mount_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mount_btn.clicked.connect(self._on_toggle)
        layout.addWidget(self._mount_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def _badge_text(self) -> str:
        """Drive letter for SFTP, protocol name for FTP/FTPS (never mounted)."""
        if self._is_ftp:
            return self._conn.protocol_label
        if self._mounted and self._mounted_letter:
            return self._mounted_letter
        return self._conn.drive_letter

    def set_mounted_letter(self, letter: str | None) -> None:
        """Show the letter the host is actually mounted on (None: its own)."""
        if letter == self._conn.drive_letter:
            letter = None
        if letter == self._mounted_letter:
            return
        self._mounted_letter = letter
        self._drive_badge.setText(self._badge_text())
        self._update_detail_text()

    def set_letter_warning(self, warn: bool) -> None:
        """Warning triangle: the drive letter is assigned to several hosts."""
        self._letter_warn_lbl.setVisible(bool(warn) and not self._is_ftp)
        self._letter_warn_lbl.setToolTip(
            tr("card.tooltip.letter_duplicate", drive=self._conn.drive_letter) if warn else ""
        )

    def _browser_tooltip(self) -> str:
        return tr("card.tooltip.ftp_browser", proto=self._conn.protocol_label)

    def update_mount_state(self, mounted: bool):
        if self._is_ftp:
            self._update_ftp_state()
            return

        self._mounted = mounted

        self.setProperty("mounted", mounted)
        self._cloud_lbl.setProperty("mounted", mounted)
        self._drive_badge.setProperty("mounted", mounted)
        self._mount_btn.setProperty("mounted", mounted)

        cloud_color = accent_tone("#00b4d8") if mounted else "#6a7a8a"
        self._cloud_lbl.setPixmap(svg_pixmap("cloud", cloud_color, 32))

        if mounted:
            self._cloud_lbl.setToolTip(tr("card.tooltip.open_path"))
            self._drive_badge.setToolTip(tr("card.tooltip.open_path"))
            self._drive_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self._cloud_lbl.setToolTip(tr("card.tooltip.mount_off"))
            self._drive_badge.setToolTip("")
            self._drive_badge.setCursor(Qt.CursorShape.ArrowCursor)

        self._ssh_btn.setIcon(svg_icon("terminal", "#aab4c4", 16))
        self._drive_badge.setText(self._badge_text())
        self._update_detail_text()
        # Editing is always possible; while mounted the edit form locks the
        # connection fields itself. Light theme needs a darker icon.
        self._edit_btn.setIcon(svg_icon("edit", "#4a5a6a" if self._theme == "light" else "#aab4c4", 15))
        self._edit_btn.setToolTip(tr("card.tooltip.edit"))
        self._edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._edit_btn.setStyleSheet(f"QPushButton#cardEditBtn:hover {{ border: 1px solid {accent_tone('#72add6')}; }}")

        if self._loading:
            return

        if mounted:
            # Red dash: the click disconnects.
            self._mount_btn.setIcon(svg_icon("minus", "#ef4444", 16))
            self._mount_btn.setText("")
            self._mount_btn.setToolTip(tr("card.tooltip.mount_on"))
        else:
            self._mount_btn.setIcon(svg_icon("arrow-right", "#aab4c4", 16))
            self._mount_btn.setText("")
            self._mount_btn.setToolTip(tr("card.tooltip.mount_off"))

        for w in (self, self._cloud_lbl, self._drive_badge, self._mount_btn):
            w.style().unpolish(w)
            w.style().polish(w)

        self.update()

    def _update_ftp_state(self):
        """Card state for FTP/FTPS: no mount toggle, the button opens the browser."""
        self._mounted = False
        self.setProperty("mounted", False)
        self._cloud_lbl.setPixmap(svg_pixmap("cloud", "#6a7a8a", 32))
        self._cloud_lbl.setToolTip(self._browser_tooltip())
        self._drive_badge.setToolTip(self._browser_tooltip())
        self._drive_badge.setCursor(Qt.CursorShape.PointingHandCursor)

        if self._theme == "light":
            _edit_active = "#4a5a6a"
        else:
            _edit_active = "#aab4c4"
        self._edit_btn.setIcon(svg_icon("edit", _edit_active, 15))
        self._edit_btn.setToolTip(tr("card.tooltip.edit"))
        self._edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._edit_btn.setStyleSheet(
            f"QPushButton#cardEditBtn:hover {{ border: 1px solid {accent_tone('#72add6')}; }}"
        )

        if self._loading:
            return

        self._mount_btn.setIcon(svg_icon("folder", "#aab4c4", 16))
        self._mount_btn.setText("")
        self._mount_btn.setToolTip(self._browser_tooltip())

        for w in (self, self._cloud_lbl, self._drive_badge, self._mount_btn):
            w.style().unpolish(w)
            w.style().polish(w)
        self.update()

    def _update_detail_text(self):
        """Set detail label with elided remote_path if it would be very long."""
        prefix = self._badge_text()
        detail = f"{prefix}  •  {self._conn.user}@{self._conn.host}:{self._conn.port}"
        self._detail_lbl.setText(detail)
        # Full text as tooltip so user can see the whole path
        self._detail_lbl.setToolTip(
            plain_tooltip(f"{self._conn.user}@{self._conn.host}:{self._conn.remote_path}")
        )

    def _build_groups_pills(self) -> QWidget | None:
        """Build small pill badges for groups/tags. Returns None if no groups."""
        if not self._conn.groups:
            return None
        
        groups = [g.strip() for g in self._conn.groups.split(",") if g.strip()]
        if not groups:
            return None
        
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        
        # Show max 3 pills, then +N indicator
        max_pills = 3
        for i, group in enumerate(groups[:max_pills]):
            pill = PlainLabel(group)
            pill.setObjectName("groupPill")
            pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            layout.addWidget(pill)
        
        if len(groups) > max_pills:
            more = PlainLabel(f"+{len(groups) - max_pills}")
            more.setObjectName("groupPillMore")
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            more.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            layout.addWidget(more)
        
        return widget

    def update_connection(self, conn: Connection):
        self._conn = conn
        self._is_ftp = bool(getattr(conn, "is_ftp", False))
        self._name_lbl.setText(conn.name)
        self._update_detail_text()
        self._drive_badge.setText(self._badge_text())
        self._ssh_btn.setVisible(not self._is_ftp)

    def set_info_active(self, active: bool):
        """Highlight card when the info panel is open for this card."""
        self.setProperty("info_active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_terminal_active(self, active: bool):
        """Highlight the SSH button when an integrated terminal session is alive."""
        if active:
            color = current_accent()
        else:
            color = "#aab4c4"
        self._ssh_btn.setIcon(svg_icon("terminal", color, 16))
        self._ssh_btn.setProperty("terminal_active", "true" if active else "false")
        self._ssh_btn.style().unpolish(self._ssh_btn)
        self._ssh_btn.style().polish(self._ssh_btn)

    def _on_cloud_clicked(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._is_ftp:
            self.open_path_requested.emit(self._conn.id)
        elif not self._mounted:
            self.show_loading(tr("card.loading.connect"))
            self.mount_requested.emit(self._conn.id)
        else:
            self.open_explorer_requested.emit(self._conn.id)

    def _on_drive_badge_clicked(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._is_ftp:
            self.open_path_requested.emit(self._conn.id)
        elif self._mounted:
            self.open_explorer_requested.emit(self._conn.id)

    def _on_toggle(self):
        if self._is_ftp:
            self.open_path_requested.emit(self._conn.id)
        elif self._mounted:
            self.show_loading(tr("card.loading.disconnect"))
            self.unmount_requested.emit(self._conn.id)
        else:
            self.show_loading(tr("card.loading.connect"))
            self.mount_requested.emit(self._conn.id)

    def contextMenuEvent(self, event):  # noqa: N802
        self.context_menu_requested.emit(self._conn.id, event.globalPos())
        event.accept()

    def show_loading(self, text=""):
        self._loading = True
        self.setProperty("loading", "true")
        self._edit_btn.setVisible(False)
        self._ssh_btn.setVisible(False)
        self._mount_btn.setEnabled(False)
        self._mount_btn.setProperty("loading", "true")
        self._mount_btn.setText(text)
        self._mount_btn.setIcon(QIcon())
        self._mount_btn.setFixedSize(QSize(118, 32))
        for widget in (self, self._mount_btn):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def hide_loading(self):
        self._loading = False
        self.setProperty("loading", "false")
        self._edit_btn.setVisible(True)
        self._ssh_btn.setVisible(not self._is_ftp)
        self._mount_btn.setEnabled(True)
        self._mount_btn.setProperty("loading", "false")
        self._mount_btn.setText("")
        self._mount_btn.setFixedSize(QSize(32, 32))
        self.update_mount_state(self._mounted)
        for widget in (self, self._mount_btn):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    @property
    def connection(self) -> Connection:
        return self._conn

    @property
    def is_mounted(self) -> bool:
        return self._mounted

    def set_debug_edit(self, enabled: bool):
        """DEBUG mode: the edit form does not lock fields while mounted."""
        if self._debug_edit == enabled:
            return
        self._debug_edit = enabled
        self.update_mount_state(self._mounted)
