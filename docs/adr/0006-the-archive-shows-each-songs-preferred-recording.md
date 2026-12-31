---
status: accepted, but how playlists are updated is to be redesigned (ADR 0008)
---

# The archive shows each song's preferred recording

A song often turns up in different sets as different recordings, such as the original in one set and a remaster in another. The DJ wants every set to be consistent, so once they choose a song's preferred recording, every set holding the song shows it, in SetLedger and in its Spotify playlist, back to the first set. The archive therefore records the songs played, in the order they were played, but not always the recording played. This reverses story 64 of the spec (#62), which kept the original recording as played. Statistics and the repeat rules count songs, not recordings, so they don't change. A set's length can change, and that is why the limits below exist.

## Considered Options

- **Keep the archive as played, and change only the Spotify playlists**, the way a stand-in works. This is an exact history, but SetLedger and Spotify would show different recordings for the same set. Rejected because the DJ wants the sets themselves consistent.
- **Change only new and planned sets.** This is simplest, but the hundreds of sets already imported would stay inconsistent. Rejected.

## Consequences

- **Every change can be undone.** SetLedger quietly keeps the recording each position held before a preferred recording replaced it, so a preference can be undone for a song or for one set. Undoing a grouping of recordings into a song undoes that song's preference too.
- **A set can keep its own recording.** When the preferred recording and the recording a set holds differ in length by more than a set limit, 30 seconds to start with, the DJ is asked whether to replace it or keep it. A kept recording stays in place when the preference is applied again. This applies wherever a preference would replace a recording: when one is first chosen, in a new import, and in a sync for a track that disappeared from Spotify.
- **Stand-ins only for songs without a preference.** Stand-ins and "no longer available" keep the original as played, but only for songs without a preferred recording. A disappeared track whose song has one is simply replaced by it, subject to the length check.
