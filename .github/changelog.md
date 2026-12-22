## What's New?

- **Classical music support (premium):** Classical albums are recognised automatically and their tracks grouped into works and movements, with dedicated composer, performer and work pages.
- **Remote Control (premium, beta):** Control playback on one of your devices from another, something like Spotify Connect. Currently only on web and iOS, coming soon to Android.
- **Audio transcoding (premium):** You can now stream at original quality, 320kbps, 128kbps or 96kbps.
- **Command palette:** Press `Cmd+K` / `Ctrl+K` to jump to any artist or album, or `/` to focus search.
- **Artist merging**: You can now merge multiple artists into one, irreversible.
- **Collectives**: You can now combine multiple artists under a collective. This is different from merging artists.
- **Word-by-word lyrics**, disabled by default. You can enable in settings.
- **Improved and polished iOS client user experience**, check changelog [here](https://github.com/swingmx/ios/releases/latest).

---

- Search scorer has been updated, to provide better results for your queries.
- **Editing artists:** You can now replace artist images and set display names.
- **Revamped collections page on the web.**
- **Drag to reorder** the queue and playlist tracks.
- **Shuffle buttons** on album, artist, playlist, mix, collection and favorites pages.
- **Collections can now be played and shuffled**.
- The web client is now available in English, Italian, Korean and Simplified Chinese.
- **Revamped listening stats** on artist and album pages.
- **Folders now follow their** `.m3u` **playlist** order when using `default` sorting (when one is present).
- **You can trigger a full scan** from the settings.
- **Improved cover art selection** for albums using image file artwork.
- **New Singles and EPs classification rules**: Album under 30 minutes; 1–3 tracks is a single, or an EP if a track runs 10+ minutes; 4–6 tracks is an EP.
- **Saved mixes** now appear on the Playlists page.
- **Back and forward on the web client** now restores the page and scroll position you left.
- **Python 3.14 support.**



## Bug fixes and other improvements

- Scrolling in the settings dialog is now fixed.
- Album release years no longer show a year off in some time zones.
- Lyrics files with non-English characters display correctly.
- Section headings such as `[Chorus]` no longer break lyrics.
- Hidden files, including macOS `._` files, are no longer picked up as tracks.
- Artist separators longer than one character, such as " x " or " feat. ", now work.
- Tracks without track or disc number tags take them from the filename.
- Folder track counts no longer include tracks from similarly named folders.
- Playlist image uploads work again, including GIFs.
- Playlists no longer count tracks that were removed from the library.
- **Per-user listening data and favorites.** Play counts, stats and favorites are no longer shared between users.

