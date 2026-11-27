# Credits

## Metadata-generator

Every Nexus and Thunderstore mod in C3ML comes from
[jimmyking9999999/Metadata-generator](https://github.com/jimmyking9999999/Metadata-generator).
Jimmy pointed me at it, and without it C3ML would only know about GitHub mods.

About every 8 hours it checks Nexus and Thunderstore for new or updated
Casualties: Unknown mods. It downloads each new version and reads the dlls, so each entry has its
BepInPlugin guids and versions, dll names and a SHA256 of the file. Nexus doesnt
give out any of that through its own API. C3ML reads `nexusmods.json` and
`thunderstore.json` from the project's GitHub Pages mirror.

The metadata is MIT licensed, copyright Casualties Manageable. Each mod keeps
whatever license its own author gave it.
