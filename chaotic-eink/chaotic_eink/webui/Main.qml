// SPDX-License-Identifier: GPL-3.0-or-later
// Chaotic Screen Manager, created by ChaoticSPARTAN1.
// Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
// Chaotic Photo Albums window: one full-window WebEngineView on the E-Ink daemon's album manager.
// Started as: qml6 Main.qml -- [--fullscreen] [--theme=dark|light] <url>   (chaotic-eink-app --albums)
import QtQuick
import QtQuick.Controls
import QtWebEngine

ApplicationWindow {
    id: win
    visible: true
    width: 1280
    height: 800
    title: "Chaotic Photo Albums"
    // the colour shown before the page paints (and while it retries): the page's own --bg
    readonly property bool light: Qt.application.arguments.indexOf("--theme=light") >= 0
    color: light ? "#f6f5f2" : "#0f0f16"
    // Gaming Mode / a Steam shortcut passes --fullscreen (chaotic-eink-app --albums decides)
    visibility: Qt.application.arguments.indexOf("--fullscreen") >= 0 ? Window.FullScreen : Window.Maximized

    property string target: Qt.application.arguments.length > 0
        ? Qt.application.arguments[Qt.application.arguments.length - 1]
        : "http://127.0.0.1:39162/ui/albums/"

    WebEngineView {
        id: view
        anchors.fill: parent
        backgroundColor: win.color
        url: win.target.indexOf("http") === 0 ? win.target : "http://127.0.0.1:39162/ui/albums/"
        settings.javascriptCanAccessClipboard: false
        settings.errorPageEnabled: false     // while the daemon starts: the theme colour, not Chromium's error page
        Component.onCompleted: forceActiveFocus()
        onLoadingChanged: function (req) { if (req.status === WebEngineView.LoadFailedStatus) retry.start() }
        // the page's B button / Close closes the window (back to the launcher in Gaming Mode)
        onWindowCloseRequested: Qt.quit()
    }

    Timer { id: retry; interval: 1500; onTriggered: view.reload() }
    Shortcut { sequence: "Ctrl+Q"; onActivated: Qt.quit() }
}
