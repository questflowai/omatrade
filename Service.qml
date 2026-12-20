import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons as Commons
import "Model.js" as Model

// Polling omatrade for the watchlist, the news and the positions.
//
// One service for the whole shell, however many monitors have a bar. It is
// also what notifies: the CLI sends a notification for each breaking story it
// has not announced before, so a second bar never means a second notification.
Item {
  id: root

  // The shell gives a plugin's settings, and whether the screen is locked, to
  // its bar widget and not to its service, so the widget passes them on.
  // Settings are null until it has: the first poll waits for them, or it could
  // announce news to someone who turned that off.
  property var settings: null
  // Nobody reads a bar behind a lock screen. Unlocking catches up at once.
  property bool paused: false

  // What the CLI last answered, part by part, so that a part that came back
  // the same changes nothing on screen.
  property var watchlist: null
  property var news: null
  property var questflow: ({ connected: false })
  property var totals: null
  property var accounts: []
  property var colors: null
  property bool mock: false
  readonly property bool connected: !!questflow.connected

  // Shared by every monitor's panel: the list showing, and whether the next
  // panel to open should start on the search field.
  property string view: "watchlist"
  property bool pendingAdd: false
  property string lastError: ""
  // The CLI is not on the path: the panel hides rather than reporting an
  // error nobody can fix from the bar. The next poll that starts clears it.
  property bool missing: false
  property double updatedAt: 0
  readonly property bool refreshing: summaryProcess.running

  // The CLI that ships inside this plugin, so `omarchy plugin add` is the
  // whole install and nothing has to be on the PATH.
  readonly property string cli: decodeURIComponent(
    String(Qt.resolvedUrl("bin/omatrade")).replace(/^(file|qs):\/\//, ""))

  // Symbol search, for adding to the watchlist from the panel: what was asked,
  // and which question the results on show are the answer to.
  property var searchResults: []
  property string searchError: ""
  property string searchQuery: ""
  property string searchAnswered: ""
  readonly property bool searching: searchQuery !== searchAnswered

  readonly property int refreshIntervalSec: {
    var value = parseInt(String(settings && settings.refreshIntervalSec
      ? settings.refreshIntervalSec : 60), 10)
    return isFinite(value) ? Math.max(15, Math.min(1800, value)) : 60
  }
  readonly property bool notify: !(settings && settings.notify === false)

  property bool _polling: false
  property bool _refreshPending: false
  // Edits made here so far. A poll that was running when one was made read the
  // list from before it.
  property int _edits: 0

  // ── Monitors ─────────────────────────────────────────────────────────────

  // One panel per monitor but a single IPC target: the first panel answers it,
  // and the next takes over when that monitor goes.
  property var panels: []
  function join(panel) { if (panels.indexOf(panel) < 0) panels = panels.concat([panel]) }
  function leave(panel) { panels = panels.filter(function (other) { return other !== panel }) }

  // ── Polling ──────────────────────────────────────────────────────────────

  function refresh() {
    // An edit on its way to the file refreshes once it is there.
    if (edit.busy) return
    if (summaryProcess.running) {
      _refreshPending = true
      return
    }
    var command = [root.cli, "summary", "--json"]
    if (root.notify) command.push("--notify")
    summaryProcess.command = command
    summaryProcess.edits = root._edits
    summaryProcess.running = true
  }

  function refreshIfStale() {
    if (Date.now() - updatedAt > 15000) refresh()
  }

  function startPolling() {
    if (_polling) return
    _polling = true
    refresh()
  }

  // Replaced only on a good answer: a failed refresh leaves the last numbers
  // on screen rather than blanking the bar.
  function accept(text) {
    var parsed = Model.parse(text)
    if (parsed.error || !parsed.data) {
      lastError = parsed.error || "omatrade returned nothing"
      return
    }
    var answer = parsed.data
    _take("watchlist", answer.watchlist || null)
    _take("news", answer.news || null)
    _take("questflow", answer.questflow || { connected: false })
    _take("totals", answer.totals || null)
    _take("accounts", answer.accounts || [])
    _take("colors", answer.colors || null)
    mock = !!answer.mock
    lastError = ""
    updatedAt = Date.now()
  }

  function _take(part, value) {
    if (JSON.stringify(root[part]) !== JSON.stringify(value)) root[part] = value
  }

  onSettingsChanged: if (settings) Qt.callLater(startPolling)
  onPausedChanged: if (!paused && _polling) refreshIfStale()

  // No widget on any bar, so no settings are coming.
  Timer {
    interval: 3000
    running: true
    onTriggered: root.startPolling()
  }

  Timer {
    interval: root.refreshIntervalSec * 1000
    repeat: true
    running: root._polling && !root.paused
    onTriggered: root.refresh()
  }

  // A theme switch is a new palette, and the CLI is what reads it.
  Connections {
    target: Commons.Color
    function onThemeShellValuesChanged() { if (root._polling) Qt.callLater(root.refresh) }
  }

  // The CLI puts a deadline on every request it makes, well inside this one.
  // This is for anything else that could hold it: each process here runs one
  // at a time, so one that never ended would be the last.
  component Watchdog: Timer {
    required property var process
    interval: 20000
    running: process.running
    onTriggered: {
      process.timedOut = true
      process.signal(9)
    }
  }

  Process {
    id: summaryProcess
    property int edits: 0
    property bool started: false
    property bool timedOut: false
    property string output: ""
    property string errors: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: summaryProcess.output = text
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: summaryProcess.errors = text
    }
    // A binary that is not there never starts: Quickshell emits neither
    // started nor exited, and only drops running.
    onStarted: {
      started = true
      root.missing = false
    }
    onRunningChanged: {
      if (running) {
        started = false
        timedOut = false
        return
      }
      if (!started) root.missing = true
      if (root._refreshPending) {
        root._refreshPending = false
        Qt.callLater(root.refresh)
      }
    }
    onExited: function (code) {
      // The edit made meanwhile is already on screen and brings its own refresh.
      if (edits !== root._edits) return
      if (timedOut) root.lastError = "Refreshing took too long and was stopped."
      else if (code !== 0) root.lastError = Model.lastLine(errors) || "omatrade exited with code " + code
      else root.accept(output)
    }
  }
  Watchdog { process: summaryProcess }

  // ── Search ───────────────────────────────────────────────────────────────

  function search(text) {
    searchQuery = (text || "").trim()
    if (!searchQuery) clearSearch()
    else if (searching) _ask()
  }

  function clearSearch() {
    searchQuery = ""
    searchAnswered = ""
    searchResults = []
    searchError = ""
    searchProcess.running = false
  }

  // One question at a time. A newer one ends the one before it rather than
  // waiting for an answer nobody needs, and is asked when that has gone.
  function _ask() {
    if (searchProcess.running) {
      if (searchProcess.query !== searchQuery) searchProcess.running = false
      return
    }
    searchProcess.query = searchQuery
    searchProcess.output = ""
    searchProcess.command = [root.cli, "tv", "search", "--json", "--", searchQuery]
    searchProcess.running = true
  }

  function _searchEnded() {
    if (searchProcess.running || !searching) return
    if (searchProcess.query !== searchQuery) {
      _ask()
      return
    }
    var parsed = Model.parse(searchProcess.output)
    searchResults = parsed.data && parsed.data.results ? parsed.data.results : []
    searchError = parsed.error || (parsed.data ? "" : "search failed")
    searchAnswered = searchQuery
  }

  Process {
    id: searchProcess
    property string query: ""
    property string output: ""
    property bool timedOut: false
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: searchProcess.output = text
    }
    onRunningChanged: if (!running) Qt.callLater(root._searchEnded)
  }
  Watchdog { process: searchProcess }

  // ── Edits ────────────────────────────────────────────────────────────────

  // Shown at once and written by the CLI, which owns the file. The refresh
  // that follows brings the truth, whatever was shown.
  function _edit(shown, args) {
    _edits++
    if (shown) watchlist = shown
    edit.run([root.cli, "--from-bar"].concat(args))
  }

  function addSymbol(found) {
    _edit(Model.withSymbol(watchlist, found), ["tv", "add", "--", found.symbol])
  }

  function removeSymbol(symbol) {
    _edit(Model.withoutSymbol(watchlist, symbol), ["tv", "remove", "--", symbol])
  }

  // Next to another symbol (before or after it), or to the top of a section.
  function moveSymbol(symbol, anchor, after, section) {
    _edit(Model.withSymbolMoved(watchlist, symbol, anchor, after, section),
      ["tv", "move", anchor ? (after ? "--after=" : "--before=") + anchor : "--section=" + section, "--", symbol])
  }

  function connectQuestflow() { _edit(null, ["login"]) }
  function disconnectQuestflow() { _edit(null, ["logout"]) }

  // One edit at a time, in order: an add and a remove racing each other on
  // the same file would leave whichever finished last.
  Process {
    id: edit
    property var queue: []
    property bool timedOut: false
    readonly property bool busy: running || queue.length > 0
    function run(command) {
      queue = queue.concat([command])
      next()
    }
    function next() {
      if (running) return
      if (!queue.length) {
        root.refresh()
        return
      }
      command = queue[0]
      queue = queue.slice(1)
      running = true
    }
    onRunningChanged: if (!running) Qt.callLater(next)
  }
  Watchdog { process: edit }

  // ── Opening things ───────────────────────────────────────────────────────

  function openTradingView(symbol) {
    Quickshell.execDetached([root.cli, "tv", "open", "--", symbol])
  }

  function openUrl(url) {
    Quickshell.execDetached([root.cli, "open", "--", url])
  }

  function openQuestflow() {
    Quickshell.execDetached([root.cli, "open"])
  }
}
