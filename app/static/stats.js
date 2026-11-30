/**
 * Stats assistant page.
 *
 * One form, one request, five visible outcomes:
 *   answered, no data, clarification needed, rate limited, error.
 * Everything from the server is placed with textContent (through CricketAI.el),
 * never as HTML, because the answer text and the SQL were written by a model.
 */
(function () {
  "use strict";

  const { apiGet, apiPost, describeError, el, clear, setStatus, copyText } = window.CricketAI;
  const byId = (id) => document.getElementById(id);

  const form = byId("ask-form");
  const questionBox = byId("question");
  const askButton = byId("ask-button");
  const statusBox = byId("status");
  const clarifyBox = byId("clarify");
  const resultBox = byId("result");

  let currentSql = "";

  /** Hide every result area before showing a new state. */
  function resetPanels() {
    clarifyBox.hidden = true;
    resultBox.hidden = true;
    setStatus(statusBox, null);
  }

  /** Fill a list with one item per string and show or hide its container. */
  function fillList(listId, blockId, items) {
    const list = byId(listId);
    clear(list);
    (items || []).forEach((item) => list.appendChild(el("li", { text: item })));
    byId(blockId).hidden = !items || items.length === 0;
  }

  /** Display one table cell; numbers are right-aligned by a class. */
  function cell(value) {
    if (value === null || value === undefined) {
      return el("td", { class: "empty", text: "n/a" });
    }
    if (typeof value === "number") {
      return el("td", { class: "num", text: String(value) });
    }
    return el("td", { text: String(value) });
  }

  /** A column is numeric when it has at least one number and nothing else but blanks. */
  function isNumericColumn(rows, index) {
    const values = rows.map((row) => row[index]).filter((v) => v !== null && v !== undefined);
    return values.length > 0 && values.every((v) => typeof v === "number");
  }

  function renderTable(columns, rows) {
    const table = byId("rows");
    clear(table);
    // Headings of numeric columns are right-aligned to sit over their numbers.
    const headRow = el("tr", {}, columns.map((name, index) =>
      el("th", { scope: "col", text: name, class: isNumericColumn(rows, index) ? "num" : null })
    ));
    table.appendChild(el("thead", {}, [headRow]));
    table.appendChild(el("tbody", {}, rows.map((row) => el("tr", {}, row.map(cell)))));
  }

  function renderAnswer(data) {
    byId("answer").textContent = data.answer;

    const numbers = byId("key-numbers");
    clear(numbers);
    (data.key_numbers || []).forEach((item) => {
      numbers.appendChild(
        el("div", {}, [el("dt", { text: item.label }), el("dd", { text: item.value })])
      );
    });
    numbers.hidden = !data.key_numbers || data.key_numbers.length === 0;

    fillList("assumptions", "assumptions-block", data.assumptions);
    fillList("caveats", "caveats-block", data.caveats);

    currentSql = data.sql || "";
    byId("sql").textContent = currentSql;

    const llm = data.llm || {};
    const source = data.cached
      ? "Served from the cache; no model call was made."
      : "Model calls: " + (llm.calls || 0) + (llm.provider ? " (" + llm.provider + ")" : "");
    byId("run-meta").textContent = source;

    byId("row-count").textContent =
      "(" + data.row_count + (data.row_count === 1 ? " row)" : " rows)");
    byId("truncated").hidden = !data.truncated;
    renderTable(data.columns || [], data.rows || []);
    resultBox.hidden = false;
  }

  function renderClarification(data) {
    byId("clarify-question").textContent = data.clarifying_question || "";
    const options = byId("clarify-options");
    clear(options);
    (data.candidates || []).forEach((candidate) => {
      const button = el("button", { type: "button", class: "chip", text: candidate.label });
      // Each candidate carries the question rewritten with an exact name.
      button.addEventListener("click", () => ask(candidate.question));
      options.appendChild(button);
    });
    clarifyBox.hidden = false;
  }

  /** Send a question and render whichever outcome comes back. */
  async function ask(question) {
    questionBox.value = question;
    updateCount();
    resetPanels();
    askButton.disabled = true;
    setStatus(statusBox, "loading", "Working it out", "Writing the query and running it.");

    const result = await apiPost("/api/stats/ask", { question: question });
    askButton.disabled = false;

    if (!result.ok) {
      const problem = describeError(result);
      setStatus(statusBox, problem.kind, problem.title, problem.message);
      return;
    }
    const data = result.data;
    if (data.status === "needs_clarification") {
      setStatus(statusBox, null);
      renderClarification(data);
      return;
    }
    if (data.status === "no_data") {
      setStatus(statusBox, "no-data", "No data", data.answer);
    } else {
      setStatus(statusBox, null);
    }
    renderAnswer(data);
  }

  function updateCount() {
    byId("question-count").textContent = String(Array.from(questionBox.value).length);
  }

  async function loadExamples() {
    const result = await apiGet("/api/stats/examples");
    if (!result.ok) {
      return; // Examples are a convenience; the page works without them.
    }
    const holder = byId("examples");
    result.data.examples.forEach((example) => {
      const chip = el("button", { type: "button", class: "chip", text: example });
      chip.addEventListener("click", () => ask(example));
      holder.appendChild(chip);
    });
  }

  /** Fill the help panel the first time it is opened. */
  async function loadSchema() {
    const holder = byId("schema");
    if (holder.childElementCount > 0) {
      return;
    }
    const result = await apiGet("/api/stats/schema");
    if (!result.ok) {
      holder.appendChild(el("p", { text: "The data description could not be loaded." }));
      return;
    }
    const coverage = result.data.coverage;
    if (coverage) {
      byId("coverage").textContent =
        coverage.competitions.join(", ") +
        ", " + coverage.first_year + " to " + coverage.last_year +
        ". Latest match in the data: " + coverage.latest_match + ".";
    }
    result.data.views.forEach((view) => {
      holder.appendChild(el("h3", { text: view.name }));
      holder.appendChild(el("p", { text: view.description }));
      const list = el("dl", { class: "columns" });
      view.columns.forEach((column) => {
        list.appendChild(el("dt", { text: column.name }));
        list.appendChild(el("dd", { text: column.description }));
      });
      holder.appendChild(list);
    });
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = questionBox.value.trim();
    if (!question) {
      setStatus(statusBox, "invalid", "Type a question first", "");
      questionBox.focus();
      return;
    }
    ask(question);
  });

  // Enter sends; Shift+Enter makes a new line, as people expect in a chat box.
  questionBox.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  questionBox.addEventListener("input", updateCount);
  byId("copy-sql").addEventListener("click", (event) => copyText(currentSql, event.currentTarget));
  byId("help").addEventListener("toggle", (event) => {
    if (event.currentTarget.open) {
      loadSchema();
    }
  });

  loadExamples();
  updateCount();
})();
