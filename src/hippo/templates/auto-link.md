# Hippo: this repository isn't linked

Hippo (persistent project memory for coding agents) is installed on this
machine, but this repository ({{repo}}) isn't linked to it. Ask the user once,
in this session, whether to link it.

- Handle the user's request first, as usual. At the end of that first reply,
  ask in one or two lines: linking gives later sessions in this repo a memory
  of its features, flows and decisions; setting it up reads the codebase with
  {{agent}}, takes a few minutes and uses their account's usage. Offer three answers:
  yes, not now, or never for this repo.
- If the session starts without a request, ask right away.
- Ask only once in this session. Don't bring it up again whatever they say.

## Their answer
- **Yes:** give them the command to run in their own terminal, in {{repo}}:

      {{user_hippo}} link

  {{docs}}
  Never run `hippo link` yourself: it runs for several minutes and ends with
  steps the user should see.
- **Not now:** run `{{later}}` (Hippo asks again in {{days}} days).
- **Never:** run `{{decline}}` (Hippo won't ask in this repo again; they can
  still run `hippo link` later).
- **No answer:** do nothing; Hippo asks again next session.
