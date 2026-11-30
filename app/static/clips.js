/**
 * Clip copy page: draft, edit, approve, export.
 *
 * The character limits are fetched from /api/clips/limits when the page
 * loads. No limit is written in this file, so changing a limit on the server
 * needs no front-end change.
 *
 * The live counter uses CricketAI.countChars, the JavaScript twin of the
 * server's validator. It is a convenience for the editor: the server checks
 * every text again when decisions are saved.
 */
(function () {
  "use strict";

  const { apiGet, apiPost, describeError, countChars, el, clear, setStatus, copyText } =
    window.CricketAI;
  const byId = (id) => document.getElementById(id);

  const form = byId("clip-form");
  const clipText = byId("clip-text");
  const draftButton = byId("draft-button");
  const statusBox = byId("clip-status");
  const draftBox = byId("draft");
  const reviewStatus = byId("review-status");

  const GROUPS = [
    { field: "headline", key: "headlines", title: "Headlines" },
    { field: "description", key: "descriptions", title: "Descriptions" },
    { field: "caption", key: "captions", title: "Captions" },
  ];

  let limits = null; // { headline, description, caption } from the server
  let clipId = null;
  const candidates = new Map(); // item id -> { field, node, textarea, state }

  // -------------------------------------------------------------------
  // Building the request
  // -------------------------------------------------------------------
  const splitNames = (value) =>
    value.split(",").map((part) => part.trim()).filter((part) => part.length > 0);

  /** Collect the form into the request body, leaving out empty optional fields. */
  function buildPayload() {
    const context = {};
    const addText = (key, id) => {
      const value = byId(id).value.trim();
      if (value) {
        context[key] = value;
      }
    };
    addText("match", "match");
    addText("over", "over");
    addText("score", "score");
    addText("event_type", "event-type");
    const teams = splitNames(byId("teams").value);
    const players = splitNames(byId("players").value);
    if (teams.length) {
      context.teams = teams;
    }
    if (players.length) {
      context.players = players;
    }
    return {
      clip_text: clipText.value,
      language: byId("language").value,
      tone: byId("tone").value,
      verify_stats: byId("verify-stats").checked,
      context: context,
    };
  }

  // -------------------------------------------------------------------
  // One candidate
  // -------------------------------------------------------------------
  /** Refresh the counter and the buttons that depend on the text length. */
  function refreshCounter(entry) {
    const max = limits[entry.field];
    const length = countChars(entry.textarea.value);
    const over = length > max;
    entry.counter.textContent = length + "/" + max;
    entry.counter.classList.toggle("over", over);
    entry.counter.setAttribute(
      "aria-label",
      length + " of " + max + " characters" + (over ? ", over the limit" : "")
    );
    entry.approve.disabled = over || length === 0;
    entry.trim.hidden = !over;
    if (!over) {
      clear(entry.suggestion);
    }
  }

  function setState(entry, state) {
    entry.state = state;
    entry.node.setAttribute("data-state", state);
    entry.approve.setAttribute("aria-pressed", String(state === "approved"));
    entry.reject.setAttribute("aria-pressed", String(state === "rejected"));
    entry.stateLabel.textContent =
      state === "approved" ? "Approved" : state === "rejected" ? "Rejected" : "";
  }

  function showMessages(entry, problems, warnings) {
    clear(entry.messages);
    (problems || []).forEach((text) =>
      entry.messages.appendChild(el("li", { class: "problem", text: text }))
    );
    (warnings || []).forEach((text) =>
      entry.messages.appendChild(el("li", { class: "warning", text: "Check: " + text }))
    );
  }

  /** Put new server-side content into an existing candidate. */
  function applyItem(entry, item) {
    entry.textarea.value = item.text;
    entry.angle.textContent = item.angle || "";
    showMessages(entry, item.problems, item.warnings);
    setState(entry, "pending");
    refreshCounter(entry);
  }

  async function regenerate(entry, id) {
    entry.again.disabled = true;
    entry.again.textContent = "Writing";
    const result = await apiPost("/api/clips/regenerate", {
      clip_id: clipId,
      field: entry.field,
      item_id: id,
      note: entry.note.value.trim(),
    });
    entry.again.disabled = false;
    entry.again.textContent = "Write another";
    if (!result.ok) {
      const problem = describeError(result);
      showMessages(entry, [problem.title + ". " + problem.message], []);
      return;
    }
    applyItem(entry, result.data.item);
  }

  /** Ask the server for a shorter version; the editor chooses whether to use it. */
  async function suggestTrim(entry) {
    const result = await apiPost("/api/clips/validate", {
      field: entry.field,
      text: entry.textarea.value,
    });
    clear(entry.suggestion);
    if (!result.ok || !result.data.suggestion) {
      entry.suggestion.appendChild(el("span", { text: "No suggestion available." }));
      return;
    }
    const proposed = result.data.suggestion;
    const use = el("button", { type: "button", class: "button-quiet", text: "Use this" });
    use.addEventListener("click", () => {
      entry.textarea.value = proposed;
      setState(entry, "pending");
      refreshCounter(entry);
    });
    entry.suggestion.appendChild(el("span", { text: "Suggested: " + proposed + " " }));
    entry.suggestion.appendChild(use);
  }

  function buildCandidate(item) {
    const textarea = el("textarea", {
      class: "candidate-text",
      rows: item.field === "headline" ? 2 : 3,
      "aria-label": item.field + " " + item.id,
    });
    const counter = el("span", { class: "counter" });
    const angle = el("span", { class: "angle" });
    const stateLabel = el("span", { class: "state-label" });
    const approve = el("button", { type: "button", class: "button-quiet", text: "Approve" });
    const reject = el("button", { type: "button", class: "button-quiet", text: "Reject" });
    const copy = el("button", { type: "button", class: "button-quiet", text: "Copy" });
    const trim = el("button", { type: "button", class: "button-quiet", text: "Suggest a trim" });
    const note = el("input", {
      type: "text",
      class: "note",
      maxlength: 200,
      placeholder: "Note for a rewrite, such as: mention the over",
      "aria-label": "Note for rewriting " + item.id,
    });
    const again = el("button", { type: "button", class: "button-quiet", text: "Write another" });
    const messages = el("ul", { class: "messages" });
    const suggestion = el("p", { class: "suggestion" });

    const node = el("li", { class: "candidate", "data-id": item.id }, [
      el("div", { class: "candidate-head" }, [
        el("span", { class: "candidate-id", text: item.id.toUpperCase() }),
        angle,
        stateLabel,
        counter,
      ]),
      textarea,
      messages,
      suggestion,
      el("div", { class: "candidate-actions" }, [approve, reject, copy, trim]),
      el("div", { class: "candidate-rewrite" }, [note, again]),
    ]);

    const entry = {
      field: item.field, node, textarea, counter, angle, stateLabel,
      approve, reject, trim, note, again, messages, suggestion, state: "pending",
    };

    textarea.addEventListener("input", () => {
      // An edit invalidates an earlier decision and the server's old findings.
      if (entry.state !== "pending") {
        setState(entry, "pending");
      }
      refreshCounter(entry);
    });
    approve.addEventListener("click", () =>
      setState(entry, entry.state === "approved" ? "pending" : "approved")
    );
    reject.addEventListener("click", () =>
      setState(entry, entry.state === "rejected" ? "pending" : "rejected")
    );
    copy.addEventListener("click", () => copyText(textarea.value, copy));
    trim.addEventListener("click", () => suggestTrim(entry));
    again.addEventListener("click", () => regenerate(entry, item.id));

    candidates.set(item.id, entry);
    applyItem(entry, item);
    return node;
  }

  // -------------------------------------------------------------------
  // Rendering a draft
  // -------------------------------------------------------------------
  function renderDraft(data) {
    clipId = data.clip_id;
    candidates.clear();

    const notices = byId("notices");
    clear(notices);
    (data.notices || []).forEach((text) => notices.appendChild(el("li", { text: text })));
    notices.hidden = !data.notices || data.notices.length === 0;

    byId("gloss-panel").hidden = !data.gloss;
    byId("gloss").textContent = data.gloss || "";
    byId("low-confidence").hidden = !data.low_confidence;

    const stats = data.verified_stats || [];
    byId("stat-panel").hidden = stats.length === 0;
    if (stats.length) {
      byId("stat-text").textContent = stats[0].text;
      byId("stat-sql").textContent = stats[0].sql;
    }

    const groups = byId("groups");
    clear(groups);
    GROUPS.forEach((group) => {
      const list = el("ol", { class: "candidates" }, (data[group.key] || []).map(buildCandidate));
      groups.appendChild(
        el("section", { class: "group" }, [
          el("h2", { text: group.title }),
          el("p", { class: "hint", text: "Up to " + limits[group.field] + " characters each." }),
          list,
        ])
      );
    });

    reviewStatus.textContent = "";
    byId("exports").hidden = true;
    draftBox.hidden = false;
  }

  // -------------------------------------------------------------------
  // Saving decisions
  // -------------------------------------------------------------------
  async function saveReview() {
    const decisions = [];
    candidates.forEach((entry, id) => {
      if (entry.state !== "pending") {
        decisions.push({ item_id: id, text: entry.textarea.value, outcome: entry.state });
      }
    });
    if (decisions.length === 0) {
      reviewStatus.textContent = "Approve or reject at least one item first.";
      return;
    }
    const result = await apiPost("/api/clips/review", { clip_id: clipId, decisions: decisions });
    if (!result.ok) {
      const problem = describeError(result);
      reviewStatus.textContent = problem.title + ". " + problem.message;
      return;
    }
    const data = result.data;
    // Show each saved text exactly as the server stored it.
    (data.items || []).forEach((saved) => {
      const entry = candidates.get(saved.item_id);
      if (entry) {
        entry.textarea.value = saved.text;
        refreshCounter(entry);
      }
    });
    (data.invalid || []).forEach((id) => {
      const entry = candidates.get(id);
      if (entry) {
        showMessages(entry, (data.invalid_details || {})[id] || ["Not saved."], []);
        setState(entry, "pending");
      }
    });
    const refused = (data.invalid || []).length;
    reviewStatus.textContent =
      "Saved " + data.saved + (data.saved === 1 ? " decision." : " decisions.") +
      (refused ? " " + refused + " could not be saved; see the notes on those items." : "");
    const approvedSaved = (data.items || []).some((saved) => saved.outcome === "approved");
    if (approvedSaved) {
      const base = "/api/clips/export/" + encodeURIComponent(clipId);
      byId("export-json").setAttribute("href", base + "?format=json");
      byId("export-csv").setAttribute("href", base + "?format=csv");
      byId("exports").hidden = false;
    }
  }

  // -------------------------------------------------------------------
  // Page wiring
  // -------------------------------------------------------------------
  function updateClipCount() {
    byId("clip-count").textContent = String(Array.from(clipText.value).length);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!clipText.value.trim()) {
      setStatus(statusBox, "invalid", "Paste the clip text first", "");
      clipText.focus();
      return;
    }
    if (!limits) {
      setStatus(statusBox, "server", "The limits could not be loaded", "Reload the page.");
      return;
    }
    draftBox.hidden = true;
    draftButton.disabled = true;
    setStatus(
      statusBox, "loading", "Drafting",
      "Writing the options and checking each one against its limit."
    );
    const result = await apiPost("/api/clips/draft", buildPayload());
    draftButton.disabled = false;
    if (!result.ok) {
      const problem = describeError(result);
      setStatus(statusBox, problem.kind, problem.title, problem.message);
      return;
    }
    setStatus(statusBox, null);
    renderDraft(result.data);
  });

  clipText.addEventListener("input", updateClipCount);
  byId("save-review").addEventListener("click", saveReview);

  (async function loadLimits() {
    const result = await apiGet("/api/clips/limits");
    if (result.ok) {
      limits = result.data;
    } else {
      const problem = describeError(result);
      setStatus(statusBox, problem.kind, problem.title, problem.message);
    }
  })();
  updateClipCount();
})();
