# Tag templates: design and plan (2026-12-25)

Approved in conversation 2026-12-25. Status: built, not yet tried on a real tag or with a real AI service.

**Goal:** design reusable label layouts with AI, leave named variables in them, and fill
those in per tag from the Fleet screen. Later, integrations set the same variables.

## Decisions

- A **Templates** screen above Apps: describe a label, the AI drafts it, refine it by
  asking again or by editing the layout and the variables, with a live preview.
- A template is an InkLayout document plus variables (`data.<name>`), each with a label, a
  type (text, number, date, yes/no, choice) and a default. It is for **one panel**.
- **Values live on the tag**, each with what set it (`manual`, or an integration's name).
  A variable without a value of its own shows the template's default.
- Double-click a tag on the shelf: a popout with the template, the fields and a preview.
  The same popout works for several selected tags; only fields that were touched are sent.
- One setter for everybody: `POST /api/templates/values {tags, values, source}`. No
  integrations are built yet.
- A tag's screen has **one owner**: applying a template stops the tag's app, and starting an
  app ends the template (both in `store.py`, so neither side can forget).
- **Battery:** saving a template sends nothing. Its tags are marked out of date until
  *Update tags*. A picture the tag already shows, or that is on its way, is not sent again.

## Approaches considered

| Way | Why (not) |
|---|---|
| Its own small service beside the app host, sharing the layout engine and queue | **Picked.** Templates are data; no Python is generated or imported |
| Each template a generated app in `inkapps/` | Reuses the app settings form, but makes code out of data and fills the Apps screen |
| One generic "template" app | An app has one layout and one set of fields for all its tags |

## Parts

1. `store.py` schema 14: `templates`, `tag_templates`; ownership, rename and forget.
2. `shelfkit/templates/service.py`: validation, values, render, apply, update. `fixed:2` filter
   in InkLayout, for prices. Tests: `tests/templates_test.py`.
3. `shelfkit/templates/draft.py`: the AI job, with the renderer's errors sent back to it.
4. `shelfkit/templates/web.py`: `/api/templates*`.
5. `static/templates.js`: the screen and the popout; hooks in `app.js` and `index.html`.
6. `shelfkit/ai/refs.py`, `static/airefs.js`: reference pictures and links in the Templates and
   Develop chats. Tests: `tests/airefs_test.py`.
7. Docs: the `shelfkit-apps` skill, `InkLayout.md`, `README.md`.

## Not in this version

Integrations themselves, lists or pictures as variables, and one template for several sizes.
