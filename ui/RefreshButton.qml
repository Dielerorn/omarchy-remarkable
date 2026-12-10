import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Glyphs.js" as G

// Icon-only reload button matching PanelActionButton's footprint and hover
// chrome, with press scale feedback and a smooth clockwise spin that finishes
// its current turn cleanly rather than snapping back mid-rotation.
BorderSurface {
  id: root

  property string iconText: G.refresh
  property string tooltipText: ""
  property color foreground: Commons.Color.foreground
  property color hoverColor: foreground
  property color activeColor: Commons.Color.accent
  property string fontFamily: Style.font.family
  property real fontSize: Style.font.icon
  property real size: Math.round(Math.max(Style.space(22), fontSize + Style.spacing.sm * 2)) | 1

  property bool focusable: false
  property bool hasCursor: false
  property bool bordered: false
  property bool outlined: false
  property bool spinning: false

  signal clicked()
  signal hovered(bool isHovered)

  activeFocusOnTab: focusable
  Keys.onReturnPressed: if (focusable) root.activate()
  Keys.onEnterPressed: if (focusable) root.activate()
  Keys.onSpacePressed: if (focusable) root.activate()

  implicitWidth: size
  implicitHeight: size
  radius: Style.cornerRadius

  property bool spinningVisual: false
  readonly property bool showFocusRing: focusable && activeFocus
  readonly property bool hot: (mouse.containsMouse || root.hasCursor) && root.enabled
  readonly property bool activeSpin: root.spinning && root.visible
  readonly property var resolvedBorderSpec: showFocusRing
    ? Border.controlSpec("focus", hoverColor, hoverColor)
    : (hot && outlined
      ? Border.controlSpec("hover-cursor", Commons.Color.accent, Commons.Color.accent)
    : hot && bordered
      ? Border.controlSpec("hover-cursor", hoverColor, hoverColor)
      : (bordered ? Border.controlSpec("normal", foreground, Commons.Color.accent) : Border.none()))

  color: mouse.pressed
    ? Style.pressedFillFor(hoverColor, hoverColor)
    : showFocusRing
      ? Style.focusFillFor(hoverColor, hoverColor)
      : (hot && !outlined
        ? Style.hoverFillFor(hoverColor, hoverColor)
        : "transparent")
  borderSpec: resolvedBorderSpec

  Behavior on color { ColorAnimation { duration: Style.duration(60) } }

  // Give a little on press, matching qs.Ui.Button.
  scale: mouse.pressed ? 0.95 : 1
  Behavior on scale {
    NumberAnimation {
      duration: Style.duration(160)
      easing.type: Easing.Bezier
      easing.bezierCurve: Style.easeOut
    }
  }

  function activate() {
    root.clicked()
    if (!root.spinning && root.visible) root.pulseOnce()
  }

  function startSpin() {
    if (Style.reduceMotion || Style.duration(800) <= 0) return
    settleAnim.stop()
    root.spinningVisual = true
    if (spinAnim.running) return
    var cur = ((iconGlyph.rotation % 360) + 360) % 360
    if (cur > 0.5) {
      spinAnim.from = cur
      spinAnim.to = cur + 360
    } else {
      spinAnim.from = 0
      spinAnim.to = 360
    }
    spinAnim.restart()
  }

  function finishSpin() {
    if (Style.reduceMotion || !root.visible) {
      spinAnim.stop()
      settleAnim.stop()
      iconGlyph.rotation = 0
      root.spinningVisual = false
      return
    }
    if (!spinAnim.running && !settleAnim.running) {
      iconGlyph.rotation = 0
      root.spinningVisual = false
      return
    }
    if (settleAnim.running) return
    var cur = ((iconGlyph.rotation % 360) + 360) % 360
    spinAnim.stop()
    iconGlyph.rotation = cur
    var remaining = 360 - cur
    if (remaining < 1) {
      iconGlyph.rotation = 0
      root.spinningVisual = false
      return
    }
    settleAnim.from = cur
    settleAnim.to = 360
    settleAnim.duration = Style.duration(Math.max(180, Math.min(600, Math.round(remaining / 360 * 650))))
    settleAnim.restart()
  }

  function pulseOnce() {
    if (Style.reduceMotion || Style.duration(550) <= 0) return
    if (spinAnim.running || settleAnim.running) return
    root.spinningVisual = true
    iconGlyph.rotation = 0
    settleAnim.from = 0
    settleAnim.to = 360
    settleAnim.duration = Style.duration(550)
    settleAnim.restart()
  }

  onActiveSpinChanged: {
    if (activeSpin) startSpin()
    else finishSpin()
  }

  onVisibleChanged: {
    if (!visible) finishSpin()
  }

  Component.onCompleted: {
    if (activeSpin) startSpin()
  }

  Connections {
    target: Style
    function onReduceMotionChanged() {
      if (Style.reduceMotion) root.finishSpin()
      else if (root.activeSpin) root.startSpin()
    }
  }

  NumberAnimation {
    id: spinAnim
    target: iconGlyph
    property: "rotation"
    from: 0
    to: 360
    duration: Math.max(1, Style.duration(800))
    easing.type: Easing.Linear
    loops: Animation.Infinite
  }

  NumberAnimation {
    id: settleAnim
    target: iconGlyph
    property: "rotation"
    to: 360
    easing.type: Easing.OutCubic
    onFinished: {
      iconGlyph.rotation = 0
      root.spinningVisual = false
    }
  }

  Text {
    id: iconGlyph
    textFormat: Text.PlainText
    // Snap to whole pixels so the glyph doesn't round away from the fill's center.
    x: Math.round((root.width - width) / 2)
    y: Math.round((root.height - height) / 2)
    transformOrigin: Item.Center
    text: root.iconText
    color: !root.enabled
      ? Qt.darker(root.foreground, 2.0)
      : (root.spinning || root.spinningVisual)
        ? root.activeColor
        : (root.hot ? (root.outlined ? Commons.Color.accent : root.hoverColor) : root.foreground)
    font.family: root.fontFamily
    font.pixelSize: root.fontSize

    Behavior on color { ColorAnimation { duration: Style.duration(150) } }
  }

  MouseArea {
    id: mouse
    anchors.fill: parent
    scale: 1 / root.scale
    hoverEnabled: true
    cursorShape: root.enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
    enabled: root.enabled
    onContainsMouseChanged: root.hovered(containsMouse)
    onClicked: {
      if (root.focusable) root.forceActiveFocus()
      root.activate()
    }
  }

  PanelToolTip {
    visible: root.tooltipText !== "" && mouse.containsMouse
    text: root.tooltipText
    fontFamily: root.fontFamily
  }
}
