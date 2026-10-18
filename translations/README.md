# Translations

The plugin uses Mod Organizer 2's built-in translation system (Qt Linguist).
MO2 loads `translations/dependency_manager_<language>.qm` from its own
`translations` folder whenever the UI language is changed, where
`<language>` is the code shown in MO2's language setting (`de`, `fr`,
`zh_CN`, ...).

## Adding a language

1. Copy `dependency_manager_en.ts` to `dependency_manager_<language>.ts`.
2. Open it in Qt Linguist (or any editor) and fill in every `<translation>`.
   Keep the `{placeholders}` exactly as they are; they are replaced with mod
   names and counts at runtime.
3. Compile it with `lrelease dependency_manager_<language>.ts` and drop the
   resulting `.qm` into MO2's `translations` folder to test it.
4. Open a pull request with the `.ts` file. The release workflow compiles
   every `.ts` in this folder and ships the `.qm` files inside the release
   archive.

## Refreshing the English source

After changing or adding strings in the plugin, run from the repository root:

```bash
python tools/update_translations.py
```

This rewrites `dependency_manager_en.ts` from the `tr()` calls in the code.
