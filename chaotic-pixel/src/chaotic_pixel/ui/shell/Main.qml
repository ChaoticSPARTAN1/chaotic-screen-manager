// SPDX-License-Identifier: GPL-3.0-or-later
// Chaotic Screen Manager, created by ChaoticSPARTAN1.
// Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
// Chaotic Pixel desktop / Gaming-Mode shell: one full-window WebEngineView on the daemon's UI.
// Started by ui/launch.py as: qml6 Main.qml -- --window-color=<#rrggbb> <url>
// The window colour (dark #0b0b10 or light #f4f4f8, see ui/theme.py) shows until the page paints.
import QtQuick
import QtQuick.Controls
import QtWebEngine

ApplicationWindow {
    id: win
    visible: true
    width: 1280
    height: 800
    title: "Chaotic Pixel"
    color: win.argValue("--window-color=", "#0b0b10")
    visibility: Window.Maximized

    property string target: Qt.application.arguments.length > 0
        ? Qt.application.arguments[Qt.application.arguments.length - 1]
        : "http://127.0.0.1:39152/ui/"

    function argValue(prefix, fallback) {
        const args = Qt.application.arguments
        for (let i = 0; i < args.length; i++) {
            const v = args[i]
            if (v.indexOf(prefix) === 0 && /^#[0-9a-fA-F]{6}$/.test(v.slice(prefix.length)))
                return v.slice(prefix.length)
        }
        return fallback
    }

    WebEngineView {
        id: view
        anchors.fill: parent
        backgroundColor: win.color
        url: win.target.indexOf("http") === 0 ? win.target : "http://127.0.0.1:39152/ui/"
        settings.javascriptCanAccessClipboard: false
        Component.onCompleted: forceActiveFocus()
        onLoadingChanged: function (req) { if (req.status === WebEngineView.LoadFailedStatus) retry.start() }
    }

    Timer { id: retry; interval: 1500; onTriggered: view.reload() }
    Shortcut { sequence: "Ctrl+Q"; onActivated: Qt.quit() }
}
