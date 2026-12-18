# Domain model

telegrind keeps a person's log of their life in a Telegram chat: they write anything, in any form, and lose nothing.
Python stores each message before any model sees it; an agent later derives facts from the log and answers questions.

How to read it: each rule ends with the test that holds it, or `held by: nothing`. `(live)` is a test on a real agent,
not in the normal run; `(wording)` only checks that the agent's prompt says it. A login and a date mark what a person
decided; `not built: #N` means the code does not do it yet. **An unmarked line was inferred by an agent: check it
before you rely on it.** `SPEC.md` is the law.

## Person
An allowed Telegram user with a private chat. Has one log, one set of facts, one lane of turns.
Code: `layout.py`, `App.allowed`.
- Nothing crosses between two people's directories; this is kept by the contract, not by a sandbox (metheoryt,
  2026-10-15). Held by: nothing.
- Anyone else, and any group, leaves no trace. `test_app.py::test_stranger_and_group_are_dropped_without_a_trace`

## Log
Everything Telegram sent for one person, as **events** (append-only) and **entries** (the current state of each
message, rebuilt from its events). Holds nothing derived. Code: `log.py`, the only writer. REQ-LOG.
- An event is committed before any network or model call about it. `test_app.py::test_failed_reaction_still_stores`
- An edit, a deletion or a restore is a new event; no event is changed (metheoryt, 2026-10-15).
  `test_log.py::test_two_edits_keep_all_three_texts`

## Entry
One message in the log: the person's, a forward, or the bot's own. Its **revision** is the number of its events.
Every entry is either a **log entry** or a **question**; only a log entry becomes facts.
Not: "record", "row" (a row is a fact's). `SPEC.md` §6 also says "log entry" for every message. Code: `Entry`, `incoming.py`.

States, independent of each other:
- present ⇄ deleted: a receipt heart put by the person, or taken off.
- log entry ⇄ addressed: ❤ put by the person, or taken off.

- Storing a log entry costs no model call (metheoryt, 2026-10-15). Held by: nothing directly.
- A reaction that changes no state writes no event, so the entry is not derived again.
  `test_log.py::test_deleted_and_restored`
- A deletion reaches the facts on the next pass, not at once.
  `test_live_gate.py::test_deleted_entry_has_no_rows_after_a_pass` (live)
- An edit never starts a turn (metheoryt, 2026-10-15). `test_app.py::test_edit_moves_the_receipt_and_the_revision`

## Receipt
The heart the bot puts on a log entry: "stored; tap to delete". It moves 💔 → ❤‍🔥 → 💘 → 💔 on each edit.
Not ❤: that one is the person's and means "addressed". Code: `receipts.py`, `App.react`.
- A question has no receipt. `test_app.py::test_a_command_gets_no_receipt_and_reaches_the_answerer`
- The log remembers the receipt: Telegram cannot be asked for it. `test_log.py::test_receipt_is_remembered_without_an_event`

## Question
An entry that starts a question turn: a reply to the bot, a `/command`, or an **addressed** entry (one the person marked
with ❤). Code: `triggers.py`, `App.address`. REQ-TRIGGER.
- No model decides what is a question, and a trailing `?` means nothing (metheoryt, 2026-10-17).
  `test_app.py::test_a_trailing_question_mark_is_a_log_entry`
- ❤ takes the entry out of the log, and its facts with it; taking ❤ off returns both (metheoryt, 2026-10-17).
  `test_app.py::test_removing_the_heart_returns_the_entry_to_the_log`; the facts half is held by: nothing.
- A reply to the bot with no words, such as a photo, is a question too (metheoryt, 2026-10-20).
  `test_app.py::test_a_wordless_reply_to_bot_is_a_question`

## Voice note
An entry whose text is its **transcript**, once there is one. The bot posts the transcript as a **transcript quote**: a
bot message replying to the note, outside every chain, whose text is a part of the note's transcript as posted. Other
bot messages can reply to a note too and are not quotes.
Code: `voice.py`, `App.on_transcript`, `App._quoted_voice`. REQ-VOICE.

Job states: pending → done | failed | too_long | skipped (no key). A restart resumes a pending one.
- A transcribed note is treated as a text message with that text (metheoryt, 2026-10-18).
  `test_voice.py::test_a_note_replying_to_the_bot_is_asked_once_transcribed`
- ❤ on the quote counts as ❤ on the note; every other reaction on a bot message is ignored (REQ-REACT-1).
  `test_app.py::test_heart_on_a_voice_note_and_on_its_transcript_quote`
- ❤ on any other bot message is ignored, also when it replies to a note (metheoryt, 2026-12-18).
  `test_app.py::test_heart_on_another_bot_reply_to_a_voice_note_is_ignored`
- A note deleted before its transcript came is not asked (metheoryt, 2026-12-18).
  `test_app.py::test_a_voice_reply_deleted_before_its_transcript_is_not_asked`
- ❤ put before the transcript waits for it (metheoryt, 2026-10-17). `test_app.py::test_heart_before_the_transcript_waits_for_it`

## Attachment
A photo or document of an entry, kept as `media/<sha256>`. Code: `media.py`.
Job states: pending → stored | failed | too_large. A restart resumes a pending one.
- Voice audio is not kept here (metheoryt, 2026-12-18).
  `test_agent.py::test_contract_promises_neither_xlsx_nor_voice_files` (wording)
- The entry is stored whether or not its file arrives. `test_media.py::test_download_retries_with_backoff_then_fails`

## Turn
One run of the agent in the person's directory. A **pass** turns unprocessed entries into facts; a **question turn**
answers a question. Code: `agent.py`, `scheduler.py`. REQ-TURN, REQ-SCHED.
- One person's turns never overlap. `test_agent.py::test_pass_and_question_of_one_person_never_overlap`
- A question turn starts with a pass of its own. `test_live_gate.py::test_question_runs_its_own_pass_first` (live)
- The quota counts question turns in the person's local day, in their time zone (`Agent.tz_of`, `Agent.day_start`).
  `test_agent.py::test_quota_is_per_local_day`
- A turn cut by a restart is forgotten: a pass is redone later, a question is not asked again.
  `test_agent.py::test_recover_forgets_stranded_turns`
- Bot secrets never reach a turn. `test_agent.py::test_question_turn_answers_links_and_stores`

## Chain
A question, its answer and the replies that continue them; they share one agent session. Code: televibe's `Chains`.
- A reply to an answer continues its chain; any other question starts a new one.
  `test_agent.py::test_new_question_is_a_new_session`

## Answer
What the person reads after a question turn: the agent's **full answer** shortened by the **editor**. A pass has no
answer, only a one-line **digest**. Code: `editor.py`, `Agent.answer`.
- A failed edit sends the full answer. `test_agent.py::test_a_failed_edit_sends_the_full_answer`
- It never ends in a period (metheoryt, 2026-10-18). `test_agent.py::test_an_edited_answer_never_ends_in_a_period`
- Data the person asked to see comes whole (metheoryt, 2026-10-26).
  `test_agent.py::test_data_asked_to_be_shown_is_the_answer_and_the_editor_keeps_it` (wording)
- A digest is posted only when the pass changed something.
  `test_agent.py::test_pass_posts_the_digest_only_when_processed_changed`
- Any change counts, an edited entry derived again included (metheoryt, 2026-12-18).
  `test_agent.py::test_a_pass_that_only_derived_an_edited_entry_again_posts_the_digest`
- The bot's fixed sentences use neither «ты» nor «вы» (metheoryt, 2026-12-18).
  `test_agent.py::test_no_fixed_sentence_says_ty_or_vy`

## Control
The one thing an answer asks with: an **offer** (one button), a **form** (tick buttons) or a **poll**. Kept as events on
the bot's entry. Code: `App.on_callback`, `App.on_poll_answer`, `Agent._supersede`. REQ-LOG-9, REQ-TURN-13.

States: open → answered (press, vote) | closed (a reply in words, or a newer answer in its chain). Never reopens.
- An answer asks at most one thing (metheoryt, 2026-10-18).
  `test_agent.py::test_contract_asks_with_controls_and_numbered_offers_are_gone` (wording)
- An offer has no "no" button: not pressing is "no" (metheoryt, 2026-10-18). Held by: nothing.
- Only the press that finds it open starts a turn. `test_app_controls.py::test_double_press_starts_one_turn`
- A retracted vote is logged and starts nothing. `test_app_controls.py::test_vote_stops_the_poll_and_asks`

## Fact
A typed row the agent derived from one entry: what happened and when. Its tables are the agent's own; there is no fixed
schema (metheoryt, 2026-10-15). Code: `agent/CLAUDE.md` writes, `facts.py` reads. REQ-FACTS, REQ-CONTRACT.
- Python only reads `facts.sqlite`, and a file it cannot read is unknown, never empty.
  `test_scope.py::test_facts_sqlite_is_opened_read_only_only`, `test_facts.py::test_a_locked_file_is_unavailable_not_empty`
- Deriving an entry again replaces its rows. `test_live_gate.py::test_correction_becomes_a_rule` (live, in part)
- Amounts in different currencies are never summed into one number. Held by: nothing.
- A bank statement comes as PDF or CSV, not XLSX (metheoryt, 2026-12-18).
  `test_agent.py::test_contract_promises_neither_xlsx_nor_voice_files` (wording)
- Money moved between the person's own accounts is a transfer, never an expense. Held by: nothing.

## Reminder
A row the agent keeps and Python sends on time, with no model. Not a fact: clearing an entry's facts leaves it alone.
Code: `reminders.py`. REQ-REMIND.

States: offered → open → done; offered → done when declined. A one-off row stays open after it is sent.
- It exists only because the person asked or accepted an offer (metheoryt, 2026-10-18). Held by: nothing.
- An offered one is never sent. `test_reminders.py::test_facts_reads_only_open_reminders`
- Moved to a later hour of the same day, it goes out again (metheoryt, 2026-12-18).
  `test_reminders.py::test_a_reminder_moved_later_the_same_day_goes_out_again`
- Moved to an earlier hour after it went out, it stays silent (metheoryt, 2026-12-18).
  `test_reminders.py::test_a_reminder_moved_earlier_after_it_went_out_stays_silent`
- A log written before this rule sends nothing twice.
  `test_reminders.py::test_a_log_from_before_the_fix_sends_nothing_twice`
- A missed one-off goes out until the end of the next day (metheoryt, 2026-12-18).
  `test_reminders.py::test_due_now`
- It counts as sent only once the message is out. `test_reminders.py::test_a_failed_send_is_retried_on_the_next_tick`

## Open questions
None now. The five first listed here were answered on 2026-12-18; their fixes are in #7-#10.
