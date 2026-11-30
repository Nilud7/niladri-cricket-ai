# Two AI tools for a cricket newsroom

*An independent demo built on open Cricsheet data. Not affiliated with any
media company, board or league.*

## The problem

Cricket desks answer two kinds of request all day, under time pressure:

* **"What's the number?"** A producer wants Bumrah's death-over economy since
  2020 before the next over. Today that means a stats specialist, a
  spreadsheet, or a search that returns someone else's number with no method.
* **"Write it up."** Every highlight clip needs a headline, a description and
  a caption, each within a platform limit, often from Hindi commentary notes,
  and often while the next clip is already cut.

Generic chatbots are fast but invent numbers. In sports media an invented
number is a correction, and corrections cost trust.

## What the demo does

**Stats assistant.** Ask in plain English. The answer arrives in seconds
with the exact query that produced it and the table behind it, so an editor
can verify before publishing. Ambiguous names get a question back, not a
guess. Questions the data cannot answer are refused, not improvised.

**Clip copy drafter.** Paste clip notes in English or Hindi; get three
headlines, descriptions and captions in English, each measured against its
character limit, with invented names or numbers flagged. An editor approves,
edits or rejects; nothing is posted automatically. A career figure can be
added, but only one read from the database.

## Why it can be trusted

* **The model never supplies a number.** Numbers come from SQL over
  ball-by-ball data; text is checked against them.
* **Shown work.** Every answer carries its SQL; every caption its sources.
* **Safety by construction.** Read-only database, a query checker that only
  allows plain reads, timeouts, rate limits.
* **Measured.** A 37-question golden set and 20 clip cases (10 Hindi), scored
  automatically against hand-written answers, with failures reported.
* **Humans decide.** Review is built in, and edit/approve rates are recorded
  so the tool's usefulness can be measured rather than claimed.

## What it costs to run

Nothing for the demo: open data, Google's Gemini free tier (or a local Ollama
model with no quota and no data leaving the building), one small container.
At newsroom scale the model becomes a paid API with a small per-call cost
(at most three calls per question, measured in every log line); everything
else stays the same.

## What a pilot could look like (4–6 weeks)

1. Point it at the desk's own licensed data alongside Cricsheet.
2. Add the house style guide to the clip prompts; tune limits per platform.
3. Single sign-on and per-team access (design in `docs/SECURITY.md`).
4. Run alongside the desk for two weeks; report accuracy, time saved per
   request, and the share of drafts approved without edits.

## Who built it

An applied AI engineer focused on LLM integration, prompt engineering and
evaluation, with production experience in Indic-language pipelines.
