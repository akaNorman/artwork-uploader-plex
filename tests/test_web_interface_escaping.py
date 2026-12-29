"""
Values from outside the app do not reach the page through innerHTML.

Run labels come from bulk import file names and scrape URLs, folder names come off disk
through /api/browse, the external URL is whatever somebody typed into the settings
form, and the signed in username comes from the identity provider. Written into innerHTML they are markup, so a label containing a script tag runs
every time somebody opens the run history or the log modal, long after whoever wrote the
label has gone. Each of those values goes into a child element with textContent instead,
which puts it on the page as text whatever it contains. It is the same reasoning as the
Apprise URL row, which assigns its URL as a property for the same reason. The two paths of
a path mapping are shown in inputs too, so they are assigned the same way.

This reads the shipped script rather than running it: there is no JavaScript test runner
here, and adding one for five call sites would cost more than it is worth. Mostly it cannot
see which element a value lands in, only that it lands in one by textContent. The clear
history table and the schedule list build their elements one by one, so a missing append
drops a value from the page, and there it follows each element up its append calls.

The run history label and outcome cells are the exception. They are built with DOM calls
rather than written as markup, and when node is installed the label cell builder runs
under it against a stand-in document that refuses innerHTML.

The status bar and the session log write their message with textContent. Server status
messages and log lines carry file names, run labels and exception text, and the page raises
two of its own: showLogsforRun puts the run label into one when a run has no log file or its
log cannot be read, and openBulkImportFile puts the file name into one when the file is
missing. None of them carries markup, and the last tests check that none in the Python
sources gains a tag, which the page would show as angle brackets. When node is installed,
updateStatus runs under it with both callers and a label that carries markup.
"""

import ast
import json
import os
import re
import shutil
import subprocess

import pytest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "static", "web_interface.js")

# The expressions the fix moved out of innerHTML, each one an outside value.
OUTSIDE_VALUES = [
    "folder.name",       # a directory name on disk, from /api/browse
    "label",             # the run label, on the delete confirmation
    "runLabel",          # the run label, on the log modal title
    "externalURL.value", # whatever has been typed into the external URL field
    "timestamp",         # the run timestamp, formatted onto the delete confirmation
    "data.username",     # the signed in user, from the identity provider or the login form
    "plexPath",          # the Plex path of a stored path mapping
    "appPath",           # the app path of a stored path mapping
]

# The outside values shown in an input, which takes its value property, and that input's class.
INPUT_VALUES = {
    "plexPath": "plex-path-input",
    "appPath": "app-path-input",
}


@pytest.fixture(scope="module")
def script():
    with open(SCRIPT, encoding="utf-8") as handle:
        return handle.read()


def _template_literals_assigned_to_inner_html(source):
    """Every template literal assigned straight to innerHTML, without its backticks."""
    templates = []
    for assignment in re.finditer(r"\.innerHTML\s*=\s*`", source):
        start = assignment.end()
        position = start
        depth = 0
        while position < len(source):
            character = source[position]
            if character == "\\":
                position += 2
                continue
            if source.startswith("${", position):
                depth += 1
                position += 2
                continue
            if character == "}" and depth:
                depth -= 1
            elif character == "`" and not depth:
                templates.append(source[start:position])
                break
            position += 1
    return templates


def _interpolations(template):
    """The expressions inside the ${...} of a template literal."""
    return re.findall(r"\$\{([^}]*)\}", template)


# A marker from the static shell of each site the fix touched.
FIXED_SITES = [
    "bi bi-folder",                 # the directory browser
    "You are about to delete run",  # the delete run confirmation
    "bi bi-file-earmark-text",      # the log modal title
    "as an allowed callback URL",   # the OIDC callback alert
    "Signed is as",                 # the signed in banner
    "path_mappings_row_",           # the path mapping row
]


@pytest.mark.unit
@pytest.mark.parametrize("marker", FIXED_SITES)
def test_the_scanner_reaches_every_site_the_fix_touched(script, marker):
    """A scanner that missed these would pass every test below without reading them."""
    templates = _template_literals_assigned_to_inner_html(script)

    assert any(marker in template for template in templates)


@pytest.mark.unit
def test_every_interpolation_in_every_template_is_read(script):
    """`[^}]*` stops at the first brace, so a nested one would hide what follows it."""
    for template in _template_literals_assigned_to_inner_html(script):
        assert len(_interpolations(template)) == template.count("${")


@pytest.mark.unit
@pytest.mark.parametrize("value", OUTSIDE_VALUES)
def test_no_outside_value_is_interpolated_into_innerhtml(script, value):
    pattern = re.compile(r"\b%s\b" % re.escape(value))
    offenders = [
        interpolation
        for template in _template_literals_assigned_to_inner_html(script)
        for interpolation in _interpolations(template)
        if pattern.search(interpolation)
    ]

    assert offenders == []


@pytest.mark.unit
@pytest.mark.parametrize("value", [value for value in OUTSIDE_VALUES if value not in INPUT_VALUES])
def test_every_outside_value_is_written_with_textcontent(script, value):
    """Moved out of innerHTML, each value still has to reach the page somewhere."""
    pattern = re.compile(r"\.textContent\s*=\s*[^;\n]*\b%s\b" % re.escape(value))

    assert pattern.search(script) is not None


@pytest.mark.unit
@pytest.mark.parametrize("value, input_class", INPUT_VALUES.items())
def test_a_path_mapping_row_sets_each_path_as_a_property(script, value, input_class):
    """The row has to exist before its inputs can be found, and toggleConfigButtons compares
    the form with the stored config, so each path is set between the two."""
    create_row = _function_source(script, "createPathMappingRow")
    assignments = list(re.finditer(r'\brow\.querySelector\("\.%s"\)\.value\s*=\s*%s;' % (input_class, value),
                                   create_row))

    assert len(assignments) == 1
    assert create_row.index("row.innerHTML") < assignments[0].start()
    assert assignments[0].end() < create_row.rindex("toggleConfigButtons();")


@pytest.mark.unit
def test_a_path_mapping_row_added_by_the_button_starts_empty(script):
    """The button's listener hands over the click event and no paths. An input given undefined
    shows the word, so each path needs its empty default."""
    assert 'addMappingBtn.addEventListener("click", createPathMappingRow);' in script
    assert re.search(r'^function createPathMappingRow\(e, plexPath = "", appPath = ""\)', script, re.MULTILINE)


# loadRunHistory and the functions it builds the label and outcome cells with.
RUN_HISTORY_FUNCTIONS = ["loadRunHistory", "runLabelCell", "runDeleteIcon", "runOutcomeCell"]
RUN_HISTORY_CELL_BUILDERS = ["runLabelCell", "runDeleteIcon", "runOutcomeCell"]


def _function_source(source, name):
    """The source of a top level function, from its declaration to its closing brace."""
    declaration = re.search(r"^function %s\(" % re.escape(name), source, re.MULTILINE)
    assert declaration is not None, name
    position = source.index("{", declaration.end())
    depth = 0
    for index in range(position, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if not depth:
                return source[declaration.start():index + 1]
    raise AssertionError(f"{name} never closes")


def _template_literals(source):
    """Every template literal in the source, without its backticks."""
    return re.findall(r"`([^`]*)`", source)


@pytest.fixture(scope="module")
def run_history_source(script):
    return "\n".join(_function_source(script, name) for name in RUN_HISTORY_FUNCTIONS)


@pytest.mark.unit
def test_the_run_history_table_takes_no_server_built_markup(script):
    assert "html_label" not in script


@pytest.mark.unit
@pytest.mark.parametrize("name", RUN_HISTORY_CELL_BUILDERS)
def test_the_run_history_cell_builders_write_no_markup(script, name):
    source = _function_source(script, name)

    assert re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", source) is None


@pytest.mark.unit
def test_the_template_scanner_reaches_the_run_history_table(run_history_source):
    """A scanner that found no templates would pass the check below without reading any."""
    assert any("formatDateTime(run.started_at)" in template
               for template in _template_literals(run_history_source))


@pytest.mark.unit
def test_no_template_literal_in_the_run_history_table_interpolates_the_label(run_history_source):
    """The label went into an inline onclick argument, where an apostrophe ended the string."""
    offenders = [
        interpolation
        for template in _template_literals(run_history_source)
        for interpolation in _interpolations(template)
        if re.search(r"\blabel(_text)?\b", interpolation)
    ]

    assert offenders == []


@pytest.mark.unit
def test_the_run_history_table_attaches_no_inline_handlers(run_history_source):
    assert "onclick" not in run_history_source


@pytest.mark.unit
def test_the_run_history_controls_are_attached_with_addeventlistener(run_history_source):
    assert re.search(r'addEventListener\("click", \(\) => deleteRun\(run\.started_at, run\.label_text\)\)',
                     run_history_source)
    assert re.search(r'addEventListener\("click", \(\) => showLogsforRun\(run\.log_file, run\.label\)\)',
                     run_history_source)
    assert re.search(r"openBulkImportFile\(label\);", run_history_source)


@pytest.mark.unit
def test_a_run_label_is_a_link_only_when_it_starts_with_https(run_history_source):
    """A label that merely contains https, a javascript: one say, never becomes an href."""
    assignments = re.findall(r"\.href\s*=\s*label;", run_history_source)
    guarded = re.findall(r'if \(label\.startsWith\("https://"\)\) \{\s*\w+\.href\s*=\s*label;',
                         run_history_source)

    assert len(assignments) == 1
    assert len(guarded) == 1


@pytest.mark.unit
def test_the_run_label_is_written_as_text(run_history_source):
    assert re.search(r"\.textContent\s*=\s*label;", run_history_source)
    assert re.search(r"\.title\s*=\s*label;", run_history_source)


# A stand-in for the parts of the DOM the label cell builder uses. Setting innerHTML, outerHTML
# or calling insertAdjacentHTML throws, so a builder that wrote markup fails the run. The cell
# comes back as a JSON tree of tags, titles, hrefs and text, along with every call the cell's
# click handlers make.
FAKE_DOCUMENT = """
const calls = [];
const deleteRun = (...args) => calls.push(["deleteRun", ...args]);
const openBulkImportFile = (...args) => calls.push(["openBulkImportFile", ...args]);
const showLogsforRun = (...args) => calls.push(["showLogsforRun", ...args]);

class FakeElement {
    constructor(tag) {
        this.tag = tag;
        this.children = [];
        this.style = {};
        this.listeners = {};
    }
    set innerHTML(value) { throw new Error(`innerHTML set on ${this.tag}`); }
    set outerHTML(value) { throw new Error(`outerHTML set on ${this.tag}`); }
    insertAdjacentHTML() { throw new Error(`insertAdjacentHTML on ${this.tag}`); }
    set textContent(value) { this.children = [String(value)]; }
    append(...nodes) { this.children.push(...nodes); }
    appendChild(node) { this.children.push(node); return node; }
    addEventListener(type, listener) { this.listeners[type] = listener; }
}

const document = {
    createElement: (tag) => new FakeElement(tag),
    createDocumentFragment: () => new FakeElement("#fragment"),
};

function serialise(node) {
    if (typeof node === "string") {
        return { text: node };
    }
    for (const listener of Object.values(node.listeners)) {
        listener({ preventDefault() {} });
    }
    return {
        tag: node.tag,
        title: node.title,
        href: node.href,
        children: node.children.map(serialise),
    };
}
"""

MARKUP = "<img src=x onerror=alert(1)>"

# A run as load_run_history sends it, for each kind of label cell, every one carrying markup.
MARKUP_RUNS = {
    "url": {"label": "https://mediux.pro/sets/" + MARKUP, "label_text": "https://mediux.io/sets/" + MARKUP,
            "label_kind": "url", "url_source": "MediUX", "url_type_icon": "brush",
            "url_type_label": "Set", "url_id": MARKUP},
    "url_error": {"label": "https://" + MARKUP, "label_text": "https://" + MARKUP, "label_kind": "url_error"},
    "kometa": {"label": "kometa_" + MARKUP, "label_text": "Kometa " + MARKUP, "label_kind": "kometa"},
    "bulk_import": {"label": MARKUP + ".txt", "label_text": MARKUP + ".txt", "label_kind": "bulk_import"},
    "text": {"label": MARKUP, "label_text": MARKUP, "label_kind": "text"},
}


def _walk(node):
    yield node
    for child in node.get("children", []):
        yield from _walk(child)


@pytest.fixture(scope="module")
def built_label_cells(script):
    if shutil.which("node") is None:
        pytest.skip("needs node to run the shipped label cell builder")
    program = FAKE_DOCUMENT + _function_source(script, "runDeleteIcon") + _function_source(script, "runLabelCell") + """
const runs = JSON.parse(process.argv[1]);
const cells = {};
for (const [kind, run] of Object.entries(runs)) {
    calls.length = 0;
    run.started_at = "2026-12-21T00:00:00+00:00";
    const cell = serialise(runLabelCell(run));
    cells[kind] = { cell, calls: calls.slice() };
}
process.stdout.write(JSON.stringify(cells));
"""
    result = subprocess.run(["node", "-e", program, json.dumps(MARKUP_RUNS)],
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.unit
@pytest.mark.parametrize("kind", list(MARKUP_RUNS))
def test_a_markup_label_reaches_the_page_as_text_in_every_kind_of_label_cell(built_label_cells, kind):
    """Each kind of label cell is built under node from a run whose label carries markup. The
    builder never touches innerHTML, makes no element but a link, an icon and a span, and the
    markup arrives whole as text, as a title, or as the value its controls hand on."""
    built = built_label_cells[kind]
    nodes = list(_walk(built["cell"]))

    assert {node["tag"] for node in nodes if "tag" in node} <= {"#fragment", "a", "i", "span"}
    shown = [node["text"] for node in nodes if "text" in node]
    shown += [node["title"] for node in nodes if node.get("title")]
    shown += [str(argument) for call in built["calls"] for argument in call[1:]]
    assert any(MARKUP in value for value in shown)


@pytest.mark.unit
def test_each_kind_of_label_cell_shows_what_load_run_history_sent(built_label_cells):
    def texts(kind):
        return [node["text"] for node in _walk(built_label_cells[kind]["cell"]) if "text" in node]

    def titles(kind):
        return [node["title"] for node in _walk(built_label_cells[kind]["cell"]) if node.get("title")]

    url_cell = built_label_cells["url"]["cell"]
    link = next(node for node in _walk(url_cell) if node.get("tag") == "a")
    assert link["href"] == MARKUP_RUNS["url"]["label_text"]
    assert link["title"] == MARKUP_RUNS["url"]["label_text"]
    assert "MediUX" in texts("url") and MARKUP in texts("url")

    assert texts("url_error") == ["\u00a0Error parsing URL"]
    assert titles("url_error") == [MARKUP_RUNS["url_error"]["label_text"]]

    assert MARKUP_RUNS["kometa"]["label_text"] in texts("kometa")
    assert MARKUP in texts("text")

    assert "Bulk Import" in texts("bulk_import")
    assert ["openBulkImportFile", MARKUP + ".txt"] in built_label_cells["bulk_import"]["calls"]

    for kind in ("url", "kometa", "bulk_import", "text"):
        assert ["deleteRun", "2026-12-21T00:00:00+00:00", MARKUP_RUNS[kind]["label_text"]] \
            in built_label_cells[kind]["calls"]
    assert built_label_cells["url_error"]["calls"] == []


@pytest.mark.unit
def test_a_url_the_server_could_not_read_still_shows_the_parse_error(script):
    """The handler marks an https label it could not parse as url_error, and the cell shows
    Error parsing URL with the label as its title. This reads the script, so it holds where
    node is missing and the label cell tests above skip."""
    cell = _function_source(script, "runLabelCell")
    branch = re.search(r'if \(run\.label_kind === "url_error"\) \{(.*?)\n    \}', cell, re.DOTALL)

    assert branch is not None
    assert "Error parsing URL" in branch.group(1)
    assert re.search(r"\.title\s*=\s*label;", branch.group(1))
    assert "innerHTML" not in branch.group(1)


@pytest.mark.unit
def test_the_status_bar_writes_its_message_as_text(script):
    """Server status messages carry file names, run labels and exception text, so the
    status bar has to put them on the page as text whatever they contain."""
    update_status = _function_source(script, "updateStatus")

    assert re.search(r"innerHTML|outerHTML|insertAdjacentHTML", update_status) is None
    assert re.search(r"\bmessageEl\.textContent\s*=\s*message;", update_status)


@pytest.mark.unit
def test_the_session_log_writes_each_line_as_text(script):
    """Server log lines carry the same file names and exception text, plus the username at
    each sign in."""
    update_log = _function_source(script, "updateLog")

    assert re.search(r"innerHTML|outerHTML|insertAdjacentHTML", update_log) is None
    assert re.search(r"\bentry\.textContent\s*=\s*message;", update_log)


STATUS_BAR_PAGE = """
class FakeClassList {
    constructor() { this.names = new Set(); }
    add(name) { this.names.add(name); }
    remove(name) { this.names.delete(name); }
    forEach(callback) { [...this.names].forEach(callback); }
}

class FakeElement {
    constructor(id) {
        this.id = id;
        this.children = [];
        this.style = {};
        this.classList = new FakeClassList();
    }
    set innerHTML(value) { throw new Error(`innerHTML set on ${this.id}`); }
    set outerHTML(value) { throw new Error(`outerHTML set on ${this.id}`); }
    insertAdjacentHTML() { throw new Error(`insertAdjacentHTML on ${this.id}`); }
    set textContent(value) { this.children = [String(value)]; }
}

const elements = {};
const document = {
    getElementById: (id) => (elements[id] = elements[id] || new FakeElement(id)),
};
const setTimeout = () => 0;
const clearTimeout = () => {};
const console = { warn() {} };
const validResponse = () => true;
const instanceId = "instance";
const bulkFileSwitcher = { options: [] };
let statusTimeout;
let logFileError;
const socket = {
    emit() {},
    once(event, handler) { handler({ success: false, error: logFileError }); },
};
"""


@pytest.fixture(scope="module")
def status_bar_messages(script):
    if shutil.which("node") is None:
        pytest.skip("needs node to run the shipped status bar")
    program = STATUS_BAR_PAGE + "\n".join(
        _function_source(script, name) for name in ("updateStatus", "showLogsforRun", "openBulkImportFile")
    ) + """
const label = process.argv[1];
const shown = {};
const show = (caller, call) => {
    call();
    shown[caller] = document.getElementById("status_message").children;
};
show("no log file", () => showLogsforRun(undefined, label));
logFileError = label;
show("unreadable log file", () => showLogsforRun("run.log", label));
show("missing bulk file", () => openBulkImportFile(label + ".txt"));
process.stdout.write(JSON.stringify(shown));
"""
    result = subprocess.run(["node", "-e", program, MARKUP],
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.unit
@pytest.mark.parametrize("caller, expected", [
    ("no log file", "No associated log file for " + MARKUP),
    ("unreadable log file", "Unable to load log file for " + MARKUP + " (" + MARKUP + ")"),
    ("missing bulk file", "Bulk import file '" + MARKUP + ".txt' not found"),
])
def test_a_markup_label_reaches_the_status_bar_as_text(status_bar_messages, caller, expected):
    """showLogsforRun and openBulkImportFile run under node with updateStatus, against a
    stand-in document that refuses innerHTML. Each puts a label carrying markup into the
    status bar, and the label arrives whole as the message text."""
    assert status_bar_messages[caller] == [expected]

TAG = re.compile(r"<[A-Za-z/]")

# Each server function whose text the page writes with textContent, and the keyword that
# names its text argument. The text is always the second positional argument.
TEXT_SINKS = [("update_status", "message"), ("update_log", "update_text")]


def _text_literals(source, function, keyword):
    """Each string literal in the text argument of every call to function, the fixed parts
    of an f-string and each operand of a concatenation included."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        if name != function:
            continue
        text = next((item.value for item in node.keywords if item.arg == keyword), None)
        if text is None and len(node.args) > 1:
            text = node.args[1]
        if text is None:
            continue
        for literal in ast.walk(text):
            if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                yield literal.value


def _markup(source, function, keyword):
    return [literal for literal in _text_literals(source, function, keyword) if TAG.search(literal)]


@pytest.mark.unit
def test_the_text_scanner_finds_markup_in_every_form_of_message():
    """A scanner that missed one of these forms would pass the source check below."""
    source = '''
update_status(instance, "<b>Saved</b>")
update_status(instance, message=f"Renamed to <i>{new_name}</i>", color="success")
notifications.update_status(instance, "Deleted " + file_name + "</span>")
update_status(instance, "Plain text with 1 < 2")
update_log(instance, "<b>a log line</b>")
update_log(instance, update_text=f"<i>{file_name}</i> by keyword")
'''

    assert _markup(source, "update_status", "message") == ["<b>Saved</b>", "Renamed to <i>", "</i>", "</span>"]
    assert _markup(source, "update_log", "update_text") == ["<b>a log line</b>", "<i>", "</i> by keyword"]


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _python_sources():
    """Every Python file of the app, leaving out the tests, hidden directories and any
    virtualenv inside the checkout."""
    for directory, subdirectories, files in os.walk(ROOT):
        subdirectories[:] = [
            name for name in subdirectories
            if not name.startswith(".") and name not in ("tests", "__pycache__")
            and not os.path.exists(os.path.join(directory, name, "pyvenv.cfg"))
        ]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(directory, name)
                with open(path, encoding="utf-8") as handle:
                    yield os.path.relpath(path, ROOT), handle.read()


@pytest.mark.unit
@pytest.mark.parametrize("function, keyword, path, literal", [
    ("update_status", "message", "artwork_curator.py", "Renamed to "),
    ("update_status", "message", "web_routes.py", "Upload rejected, "),
    ("update_log", "update_text", "artwork_curator.py", "' to '"),
    ("update_log", "update_text", "web_routes.py", "\N{NO ENTRY} Webhook request rejected (missing or invalid token)"),
])
def test_the_text_scanner_reaches_the_app_sources(function, keyword, path, literal):
    """A walk that found no calls would pass the check below without reading any."""
    sources = dict(_python_sources())

    assert literal in list(_text_literals(sources[path], function, keyword))


@pytest.mark.unit
@pytest.mark.parametrize("function, keyword", TEXT_SINKS)
def test_no_server_text_in_the_python_sources_carries_markup(function, keyword):
    """The status bar and the session log write their text as text, so a tag in one would
    show on the page as angle brackets rather than as formatting."""
    offenders = {
        path: markup
        for path, source in _python_sources()
        if (markup := _markup(source, function, keyword))
    }

    assert offenders == {}


def _remaining_log_references(source):
    """The name bound by the loop over data.remaining_logs, and each line that reads one of
    its two fields."""
    loop = re.search(r"data\.remaining_logs\.forEach\(\(?(\w+)", source)
    assert loop is not None, "no loop over data.remaining_logs"
    name = loop.group(1)
    field = re.compile(r"\b%s\.(file_name|reason)\b" % re.escape(name))
    return name, [line.strip() for line in source.splitlines() if field.search(line)]


@pytest.mark.unit
def test_the_clear_history_summary_reads_both_fields_of_each_remaining_log(script):
    """A scanner that found neither field would pass the check below without reading any."""
    name, lines = _remaining_log_references(_function_source(script, "clearHistory"))

    assert any(f"{name}.file_name" in line for line in lines)
    assert any(f"{name}.reason" in line for line in lines)


@pytest.mark.unit
def test_the_clear_history_summary_writes_each_remaining_log_as_text(script):
    """A log file name comes from the run label, so a bulk file name with a tag in it gives a
    log file name with the tag in it. The table of log files the history could not delete
    puts each name and its reason in a cell with textContent, never through innerHTML."""
    clear_history = _function_source(script, "clearHistory")
    name, lines = _remaining_log_references(clear_history)
    as_text = re.compile(r"^\w+\.textContent\s*=\s*%s\.(file_name|reason);$" % re.escape(name))

    assert [line for line in lines if not as_text.match(line)] == []
    assert re.search(r"insertAdjacentHTML|outerHTML", clear_history) is None


def _nested_function_source(source, name):
    """The source of a function declared inside another, from its declaration to its
    closing brace."""
    declaration = re.search(r"^[ \t]+function %s\(" % re.escape(name), source, re.MULTILINE)
    assert declaration is not None, name
    return _function_source(source[declaration.start():].lstrip(" \t"), name)


@pytest.mark.unit
def test_the_schedule_description_reads_the_schedule_fields(script):
    """A scanner that found another function would pass the checks below without reading
    the schedule fields."""
    describe = _nested_function_source(script, "describeSchedule")

    assert "s.time" in describe
    assert "s.interval_value" in describe


@pytest.mark.unit
def test_the_schedule_description_builds_no_markup(script):
    """The daily time and the interval reach the server as typed and are stored as they
    are, so the schedule list puts them on the page as text, never through innerHTML."""
    describe = _nested_function_source(script, "describeSchedule")

    assert TAG.search(describe) is None
    assert re.search(r"innerHTML|outerHTML|insertAdjacentHTML", describe) is None
    assert re.search(r"innerHTML\s*=\s*describeSchedule", script) is None


def _parents(source):
    """Each element passed to an append or appendChild call, and the element it went into."""
    parents = {}
    for call in re.finditer(r"\b(\w+)\.append(?:Child)?\(([\w\s,\"]*)\)", source):
        for child in call.group(2).split(","):
            if re.fullmatch(r"\w+", child.strip()):
                parents[child.strip()] = call.group(1)
    return parents


def _ancestors(source, name):
    """The elements name went into, one append at a time, nearest first."""
    parents, chain = _parents(source), []
    while name in parents and parents[name] not in chain:
        name = parents[name]
        chain.append(name)
    return chain


def _assigned(source, property_pattern):
    """Each element name that property_pattern, a regex for a property assignment, follows."""
    return re.findall(r"\b(\w+)%s" % property_pattern, source)


@pytest.mark.unit
def test_each_remaining_log_reaches_the_modal_in_a_table_cell(script):
    """A cell written with textContent but never appended leaves the summary without the
    log files the history could not delete, and every check above still passes."""
    clear_history = _function_source(script, "clearHistory")
    name, _ = _remaining_log_references(clear_history)
    tags = dict(re.findall(r'\b(\w+)\s*=\s*document\.createElement\("(\w+)"\)', clear_history))
    cells = _assigned(clear_history, r"\.textContent\s*=\s*%s\.(?:file_name|reason);" % re.escape(name))

    assert len(cells) == 2
    for cell in cells:
        chain = _ancestors(clear_history, cell)
        assert [tags.get(element) for element in [cell] + chain[:-1]] == ["td", "tr", "tbody", "table"]
        assert chain[-1:] == ["modalMessage"]


@pytest.mark.unit
def test_the_remaining_log_table_heads_its_two_columns(script):
    clear_history = _function_source(script, "clearHistory")
    tables = re.findall(r'\b(\w+)\s*=\s*document\.createElement\("table"\)', clear_history)

    assert len(tables) == 1
    assert re.search(r"\b%s\.innerHTML\s*=\s*'<thead>[^']*>Log File<[^']*>Reason<[^']*</thead>';" % tables[0],
                     clear_history)


@pytest.mark.unit
def test_each_part_of_the_schedule_description_reaches_the_schedule_list(script):
    """describeSchedule hands back a fragment, so a part never appended to it, or a fragment
    never appended to the row's label, drops out of the list with every check above green."""
    describe = _nested_function_source(script, "describeSchedule")
    fragments = re.findall(r"\b(\w+)\s*=\s*document\.createDocumentFragment\(\);", describe)
    badges = _assigned(describe, r"\.textContent\s*=\s*formattedNextRun;")
    icons = _assigned(describe, r"\.className\s*=\s*`[^`]*\$\{iconClass\}[^`]*`;")

    assert len(fragments) == 1 and len(badges) == 1 and len(icons) == 1
    assert _assigned(describe, r"\.title\s*=\s*titleText;") == icons
    for part in ["text", badges[0], icons[0]]:
        assert _ancestors(describe, part) == fragments, part
    assert re.search(r"\breturn %s;" % fragments[0], describe)

    render = _nested_function_source(script, "renderScheduleList")
    labels = _assigned(render, r"\.appendChild\(describeSchedule\(s\)\);")

    assert len(labels) == 1
    assert _ancestors(render, labels[0])[-1:] == ["scheduleListEl"]
