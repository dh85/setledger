# Spotify Playlist

Turns a Spotify playlist into a track list of now-playing lines for display as TextMeshPro rich text.

## Language

**Playlist**:
A Spotify playlist the signed-in user can read, named by its URL, `spotify:playlist:` URI or bare ID.

**Item**:
One entry in a playlist, in playlist order: a track, an episode or an unavailable item.
_Avoid_: Entry, song

**Track**:
A music item with a title and one or more artists. Local files count as tracks.
_Avoid_: Song

**Episode**:
A podcast episode in a playlist. Episodes are left out of the track list.

**Unavailable item**:
An item Spotify returns with no content, for example because it was removed. Left out of the track list.

**Artists**:
Every named artist credited on a track, in Spotify's order, joined with `, `. A local file's artist can have no name, and is left out.
_Avoid_: Main artist, primary artist

**Now-playing line**:
The rich-text line shown for one track: the music-notes sprite, a bold yellow `NOW PLAYING`, a bullet, then the artists and title in pink, separated by an em dash, or the title alone when a track has no named artists. Always one line. The artists and title are shown literally, never read as tags, and line breaks in them show as spaces.

**Track list**:
The now-playing lines for every track in a playlist, one per line, in playlist order.
_Avoid_: Formatted list, setlist
