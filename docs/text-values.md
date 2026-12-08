# Passing text as written

Azure CLI reads the value of many options as *shorthand syntax*, a short way to write JSON. Options
that take free text, such as `--message` in `az sre thread send`, are read the same way. For almost
any text, that changes nothing. This page lists the few values it changes, and how to pass them as
written.

## The values Azure CLI reads differently

Azure CLI reads a free-text value as shorthand syntax when it:

- starts with a single quote (`'`). It's read as a quoted string: `'yes'` sends `yes`, and
  `'yes' please` fails, because text follows the closing quote;
- is exactly `null`. It's read as no value, so an option that needs a value, such as `--message`,
  fails;
- is exactly `??`. Azure CLI shows the option's help instead of running the command.

A command that fails this way sends nothing. Any other value is passed as written, including one
with a single quote that isn't the first character, such as `Why don't pods start?`.

## How to pass such a value as written

Wrap the value in single quotes, and write each single quote inside it as `'/`. Then put the whole
value in double quotes, so that the shell passes the single quotes on.

| To send | Pass |
|---|---|
| `'yes', go ahead` | `--message "''/yes'/, go ahead'"` |
| `it's` | `--message "'it'/s'"` (or just `--message "it's"`) |
| `null` | `--message "'null'"` |
| `??` | `--message "'??'"` |

Azure CLI's [guide to shorthand syntax](https://aka.ms/cli-shorthand) covers the rest of the syntax,
which options that take objects or lists use.
