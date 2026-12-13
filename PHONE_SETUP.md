# Setting it up for someone else's phone

This is for the case where you do the setup and another person, who can't see the screen,
does the playing: on their phone, by voice, through an assistant app they already use.

Assistants like Meta's Muse and OpenAI's ChatGPT (including its dots) do not connect to a
program on your laptop or on the phone. They connect from the company's cloud to a public
HTTPS address. So there are three parts:

1. Put the server on the internet, with a disk that survives restarts.
2. Connect the player's assistant account to it, once.
3. Try it by voice on your own phone before handing it over.

## 1. Host the server

Any host that runs a Docker container, gives it an HTTPS address, and can attach a persistent
disk will do. The `Dockerfile` in this folder is ready to use. The host needs:

| Setting | Value |
| --- | --- |
| Start command | already in the Dockerfile: `voice-crossword-mcp --http --host 0.0.0.0` |
| Port | the server listens on `$PORT`, default 8000 |
| Health check | `GET /health` |
| Persistent disk | mounted at `/data` (saved games and downloaded puzzles) |
| Secret | `VOICE_CROSSWORD_TOKENS`, see below |

Make an access token for each person who will use the server:

```bash
voice-crossword-mcp --make-token        # prints something like 3fJ0...32 characters
```

and set them as one secret, `name=token` pairs separated by commas:

```
VOICE_CROSSWORD_TOKENS=mom=<her token>,me=<your token>
```

Each token is that person's password and also the key to their own saved games, so you can test
with yours without touching hers. The server refuses to start on a public address without tokens.

Check it from your computer (replace the host and token):

```bash
curl https://YOUR-HOST/health
curl -X POST https://YOUR-HOST/mcp \
  -H "Authorization: Bearer YOUR-TOKEN" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"crossword_start","arguments":{}}}'
```

The second command should come back with a `say` that begins "Welcome."

A token can be sent two ways, because assistants differ in what they let you enter:

- as a header: `Authorization: Bearer <token>` with the address `https://YOUR-HOST/mcp`
- inside the address: `https://YOUR-HOST/mcp/<token>`, for an assistant that only takes a URL

Treat an address with a token in it like a password.

## 2. Connect the assistant

What follows comes from each company's help pages and from third-party write-ups, read in
December 2026. These products are new and changing; where something could not be confirmed, it
says so. Do this signed in to the player's account.

### Muse (Meta)

Muse has no settings form for this. You ask it, in a chat, to build a custom connector. Send it:

> Create a Custom Connector for a remote MCP server and connect to it.
> Name: Crossword. Transport: remote streamable HTTP. URL: https://YOUR-HOST/mcp.
> Auth: a bearer token sent in the Authorization header. Open the secure credentials store so I
> can enter the token there, not in this chat.
> Then list its tools and call crossword_start to confirm it works. Save this so it is available
> in every conversation. Whenever I mention a crossword, call crossword_start first and follow
> the how_to_host instructions it returns. I can't see the screen, so do everything by voice and
> never ask me to tap or read anything.

Enter the player's token when Muse opens its credentials prompt.

Not confirmed: whether Muse's voice conversations can call a custom connector, and whether the
connector is offered in the WhatsApp version. Test both before relying on them.

### ChatGPT and dots (OpenAI)

A custom server is added in ChatGPT on the web, not in the phone app:

1. On chatgpt.com, open Plugins, press the plus button, and choose "Add custom MCP server".
2. Name: Crossword. Server URL: `https://YOUR-HOST/mcp/<token>`. Authentication: No authentication
   (the token in the address is the lock; ChatGPT has no field for a fixed bearer token).
3. Accept the warning, choose "Create as a plugin", and install it.

Three things to know before choosing this route:

- **Plan.** OpenAI's help page lists custom servers for Business, Enterprise and Edu, and says Pro
  accounts can connect them with read-only tools. Read-only is not enough to play: entering an
  answer is a write.
- **Confirmations.** ChatGPT asks for confirmation before write actions, and asks again in each
  new conversation. For a player who can't see the screen, a confirmation button is a wall.
- **Dots.** OpenAI says a dot uses the plugins installed on the account, but does not say that a
  custom server counts. Ask the dot "call crossword_start" and see whether it can.

## 3. Try it by voice first

On your own phone, signed in with your own token, in the assistant's voice mode:

1. "Let's do a crossword." It should welcome you and offer puzzles without you touching the screen.
2. "Open puzzle 155." Then "Read the first clue."
3. Give an answer. It should spell it back.
4. "What's nearly done?" and "What crosses the second letter?"
5. Close the app, reopen it, start a new voice conversation and say "Resume my crossword."
6. Watch the screen the whole time for anything that needs a tap: permission prompts,
   confirmation buttons, "allow this tool" dialogs. Each one is something the player can't do alone.

If step 6 turns up prompts that can't be switched off, that assistant isn't a fit, however well
the rest works.

## What the server does to make this easier

- `crossword_start` is the first tool in the list and its description says to call it first. It
  returns the hosting instructions along with the welcome, for assistants that ignore the
  instructions an MCP server sends when it connects.
- The first 500 characters of those instructions stand on their own, because some assistants keep
  only the beginning.
- Every tool that only reads is marked read-only, so assistants that ask before write actions ask
  as rarely as possible.
- Nothing ever tells the player to look at, tap or type something.
