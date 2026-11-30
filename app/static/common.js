/**
 * Shared browser helpers for both pages.
 *
 * Three things live here:
 *   1. Text normalisation and character counting. This mirrors
 *      app/core/validators/text_limits.py exactly, so the live counter in the
 *      browser and the validator on the server always agree.
 *   2. A small fetch wrapper that returns one predictable result shape.
 *   3. DOM helpers that only ever set text, never HTML, so nothing a model or
 *      a user typed can be interpreted as markup.
 *
 * The file is plain JavaScript with no build step. It attaches a single
 * `CricketAI` object to the page, and also exports the same object under
 * Node so tests/clips/test_js_parity.py can run the counting code directly.
 */
(function (root) {
  "use strict";

  // ---------------------------------------------------------------------
  // Text normalisation (keep these two tables identical to the Python ones)
  // ---------------------------------------------------------------------
  // Code points written as numbers; a [low, high] pair is an inclusive range.
  const WHITESPACE_CODES = [
    0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x20, 0x85, 0xa0, 0x1680,
    [0x2000, 0x200a], 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
  ];
  const INVISIBLE_CODES = [
    [0x00, 0x08], [0x0e, 0x1f], [0x7f, 0x84], [0x86, 0x9f], 0x200b, 0x2060, 0xfeff,
  ];

  /** Build a regular-expression character class from a table of code points. */
  function charClass(codes) {
    const escape = (code) => "\\u" + code.toString(16).padStart(4, "0");
    const parts = codes.map((code) =>
      Array.isArray(code) ? escape(code[0]) + "-" + escape(code[1]) : escape(code)
    );
    return "[" + parts.join("") + "]";
  }

  const WHITESPACE_RUN = new RegExp(charClass(WHITESPACE_CODES) + "+", "g");
  const INVISIBLE_CHARS = new RegExp(charClass(INVISIBLE_CODES), "g");
  const EDGE_SPACES = /^ +| +$/g;

  /**
   * Canonical form used for counting: Unicode NFC, invisible characters
   * removed, every run of whitespace collapsed to one space, ends trimmed.
   */
  function normalizeText(text) {
    return String(text)
      .normalize("NFC")
      .replace(INVISIBLE_CHARS, "")
      .replace(WHITESPACE_RUN, " ")
      .replace(EDGE_SPACES, "");
  }

  /**
   * Length in Unicode code points after normalisation. Array.from splits a
   * string by code point, so an emoji outside the basic plane counts once,
   * matching Python's len().
   */
  function countChars(text) {
    return Array.from(normalizeText(text)).length;
  }

  // ---------------------------------------------------------------------
  // HTTP
  // ---------------------------------------------------------------------
  /**
   * Call the JSON API. Always resolves (never rejects) with:
   *   { ok: true,  status, data }
   *   { ok: false, status, error: { code, message, detail }, retryAfter }
   * A status of 0 means the request never reached the server.
   */
  async function api(method, path, body) {
    const options = { method: method, headers: { Accept: "application/json" } };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch (networkError) {
      return {
        ok: false,
        status: 0,
        error: {
          code: "network",
          message: "Could not reach the server. Check that it is running, then try again.",
          detail: null,
        },
        retryAfter: null,
      };
    }
    let data = null;
    try {
      data = await response.json();
    } catch (parseError) {
      data = null;
    }
    if (response.ok) {
      return { ok: true, status: response.status, data: data };
    }
    const fallback = {
      code: "http_error",
      message: "The server returned an error (" + response.status + ").",
      detail: null,
    };
    return {
      ok: false,
      status: response.status,
      error: (data && data.error) || fallback,
      retryAfter: Number(response.headers.get("Retry-After")) || null,
    };
  }

  const apiGet = (path) => api("GET", path);
  const apiPost = (path, body) => api("POST", path, body);

  /**
   * Turn a failed API result into a heading and a sentence for the page.
   * `kind` names the visual state so each failure looks different.
   */
  function describeError(result) {
    const error = result.error || {};
    const detail = error.detail ? " " + error.detail : "";
    if (result.status === 429 || error.code === "llm_rate_limited") {
      const wait = result.retryAfter
        ? "Try again in about " + result.retryAfter + " seconds."
        : "Wait a minute, then try again.";
      return {
        kind: "rate-limited",
        title: "Too many requests",
        message:
          (error.code === "llm_rate_limited"
            ? "The free model quota is used up for now. "
            : "This page has sent too many requests. ") + wait,
      };
    }
    if (result.status === 400) {
      return { kind: "invalid", title: "Check what you entered", message: error.message || "" };
    }
    if (result.status === 404) {
      return { kind: "invalid", title: "Not found", message: error.message || "" };
    }
    if (result.status === 422) {
      return {
        kind: "unanswerable",
        title: "That could not be answered",
        message: (error.message || "") + detail,
      };
    }
    if (result.status === 502) {
      return {
        kind: "server",
        title: "The language model is not responding",
        message: (error.message || "") + detail,
      };
    }
    if (result.status === 0) {
      return { kind: "server", title: "No connection", message: error.message || "" };
    }
    return {
      kind: "server",
      title: "Something went wrong",
      message: (error.message || "The server reported an error.") + detail,
    };
  }

  // ---------------------------------------------------------------------
  // DOM
  // ---------------------------------------------------------------------
  /**
   * Create an element. `props.text` is set with textContent, so content is
   * always treated as text. Other props become attributes; `class` sets the
   * class list. Children are appended in order.
   */
  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(([name, value]) => {
      if (value === null || value === undefined || value === false) {
        return;
      }
      if (name === "text") {
        node.textContent = String(value);
      } else if (name === "class") {
        node.className = String(value);
      } else {
        node.setAttribute(name, value === true ? "" : String(value));
      }
    });
    (children || []).forEach((child) => child && node.appendChild(child));
    return node;
  }

  /** Remove every child of a node. */
  function clear(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  /** Show a status message in a live region, or hide it when `state` is null. */
  function setStatus(node, state, title, message) {
    clear(node);
    if (!state) {
      node.hidden = true;
      node.removeAttribute("data-state");
      return;
    }
    node.hidden = false;
    node.setAttribute("data-state", state);
    if (title) {
      node.appendChild(el("p", { class: "status-title", text: title }));
    }
    if (message) {
      node.appendChild(el("p", { text: message }));
    }
  }

  /** Copy text to the clipboard and briefly confirm on the button. */
  async function copyText(text, button) {
    const original = button.textContent;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
    } catch (clipboardError) {
      button.textContent = "Copy failed";
    }
    window.setTimeout(() => {
      button.textContent = original;
    }, 1500);
  }

  const exported = {
    normalizeText: normalizeText,
    countChars: countChars,
    apiGet: apiGet,
    apiPost: apiPost,
    describeError: describeError,
    el: el,
    clear: clear,
    setStatus: setStatus,
    copyText: copyText,
  };

  root.CricketAI = exported;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  }
})(typeof window !== "undefined" ? window : globalThis);
