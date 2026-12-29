# plonk

A Usenet newsreader for the terminal, with classic killfiles, scoring that learns what you actually read, and summaries of threads too long to read.

*Plonk* is the sound of someone landing at the bottom of your killfile.

![Threads sorted by score](assets/threads.png)

## Quick start

You need [uv](https://docs.astral.sh/uv/). Put your news server in `~/.config/plonk/config.toml`:

```toml
[server]
host = "news.gmane.io"      # mailing lists as newsgroups, no account needed
port = 119                  # default: 563 with TLS, 119 without. TLS on 119 uses STARTTLS
# tls = true
# username = "you"
# password = "secret"       # or set PLONK_PASSWORD
```

Then, in a clone of this repo:

```sh
uv run plonk
```

Press `a` to find a group. The results show how many posts each group got in the last 30 days and when the last one was, so you can skip the dead ones. For real Usenet groups, use a server such as `news.eternal-september.org` with a free account. Only turn `tls` off for a server you don't log in to: the password would travel in plain text.

## Keys

| Key | |
|---|---|
| `space` | Open the best unread thread; in a post, page down and then go to the next unread one |
| `n` | Next unread post |
| `+` / `-` | More / less like this |
| `K` | *Plonk*: add the author to the killfile |
| `d` | Kill the thread, with all future replies. Press it again on a killed thread to undo |
| `s` | Summarize the thread |
| `e` | Explain the score |
| `c` | Catch up: mark everything as read |
| `x` | Show what was killed |
| `a` / `u` / `r` | Add a group / unsubscribe / refresh |
| `esc`, `q` | Back, quit |

## Killfile

`~/.config/plonk/killfile` has one rule per line, in the style of `rn`: `/pattern/modifiers:command`.

```
/make money fast/:j             junk by subject
/troll@example\.com/f:j         junk by author
/^Xref:( \S+){6}/h:j            junk crossposts to five or more groups
/asyncio/:+50                   move up instead
[comp.lang.*]                   the rules below only apply to these groups
/homework/:-30
```

Patterns are Python regular expressions. `f` matches the From line, `h` all known headers (Subject, From, Message-ID, References, Lines, Xref), and `c` makes the pattern case-sensitive. Rules are read when plonk starts.

## How the scoring learns

plonk notes which posts you keep open for three seconds or more, which you only glance at, and which you leave unread when you catch up. `+` and `-` count for more than any of that. A small logistic regression over author, thread, group and subject words turns this into up to 50 points either way, once it has seen at least five posts you wanted and five you didn't.

- **It only sorts.** Nothing is hidden unless you wrote a rule or pressed a key.
- **It explains itself.** `e` lists every reason and its points.
- **It stays on your machine,** in `~/.local/share/plonk/plonk.db`.

## Summaries

`s` sends the thread's posts, with the authors' names but not their addresses, to the Claude API and streams back a summary. It's the only feature that sends anything anywhere other than your news server, and nothing is sent until you press it.

Run `ant auth login` or set `ANTHROPIC_API_KEY` to use it. The default model is `claude-opus-5-5`; for a cheaper one, set it in the config:

```toml
[summary]
model = "claude-sonnet-5-5"
```

A summary is saved until the thread gets new posts. It covers the posts plonk has fetched, which for a new group are the latest 500 (`fetch_limit`, at the top of the config).

## Limits

plonk only reads: it can't post yet. Binary posts are recognized but not decoded.

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
