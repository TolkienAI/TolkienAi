# The skill library

Skills shipped with TolkienAI. Each folder holds one `SKILL.md`: front matter with
`name:` and `description:`, then the know-how in plain markdown. A skill is text — it
never adds a tool or a permission. Install one into a bot with
`POST /api/v1/skills/<name>/install {"bot": "<id>"}`; it then joins that bot's turns
only when a message is about it. The owner's own library is `~/.tolkienai/skills/`
(it wins over a skill here with the same name).
