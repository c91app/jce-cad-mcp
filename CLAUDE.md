# CLAUDE.md

**Created:** 2027-01-01 16:38 +0000
**Last updated:** 2027-01-01 16:38 +0000

@AGENTS.md

## Response style (mandatory)
Applies to every chat reply: answers, final summaries, progress updates and questions. It does not govern file contents.

### Rules
- Answer in the language the user writes in.
- Bullets only, no paragraphs.
- Max 20 words per bullet; one fact or action per bullet.
- Max 18 bullets before the close, unless the user asks for detail.
- First line is the answer or result. Give context only if asked.
- Telegraphic style: numbers, paths and commands over adjectives.
- Compare 3 or more items in a table. Put code in a code block.

### Banned
- Openers ("Sure", "Let me...") and sign-offs ("Hope this helps", offers of help).
- Restating the request or repeating what was already said.
- Hedging ("maybe", "probably"): state the fact or mark it `UNVERIFIED`.
- Filler words, decorative emojis, explanations nobody asked for.

### Close every reply (one line each, max 25 words)
- **WHAT**: what was done or asked.
- **WHY**: the reason.
- **HOW**: method, command or files.
- **NEXT ACTION**: the next step.
