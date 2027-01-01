# SetLedger

A DJ's archive of performed sets, and a planner for new ones that avoids repeats and keeps sets fresh. Apple Music is its provider (ADR 0008). It also turns a playlist into a track list of now-playing lines for display as TextMeshPro rich text.

The code still reads Spotify until the move to Apple Music is built. The track list, a first import of set playlists into the archive, and asking Claude about sets, songs and plays exist in the code so far. The rest is agreed in `docs/setledger-decisions.md` but not yet built.

## Language

### Sets

**Venue**:
A place where the DJ plays sets, known by one standard name, such as DD Rock, Pepsi Blues or Peaches & Cream.
_Avoid_: Club, location, gig

**Set**:
An ordered selection of tracks for one DJ performance at one venue on one set date. A venue has at most one set per set date.
_Avoid_: Setlist, gig, playlist (a playlist is where a set may come from, not the set itself)

**Performed set**:
A set that has been played, in exactly the order it was played.

**Planned set**:
A set prepared for a performance that hasn't happened yet. It becomes a performed set once its set date has passed.

**Dedication set**:
A set devoted to one artist, so that artist appears more than once. Rare.

**Direction**:
The musical style a planned set leans towards, such as alt rock or metal, chosen to differ from the venue's recent sets.
_Avoid_: Theme (a theme is a special night's label), genre (one direction can span several)

**Set length**:
The time the DJ has for a set. A planned set's recordings must fit within it.

**Slot**:
Where the DJ's set falls in the night's line-up: first, middle or last. The first slot starts quiet for its first 15 to 20 minutes.
_Avoid_: Position (a track has a position in a set)

**Set date**:
The date of the night a set started, even when it ran past midnight.

**Theme**:
An optional label for a special night, such as Xmas or Halloween. It doesn't change which set it is.
_Avoid_: Tag, event

**Odd name**:
A playlist name that holds a date but doesn't name a set exactly as `<venue> <YYYY.MM.DD>[ (<theme>)]`: another date format, an impossible date, no venue, or extra text. The DJ says which set it is, or that it isn't a set, and the answer is kept while the playlist keeps that name. A name with no date isn't an odd name: the playlist isn't a set.
_Avoid_: Near-miss (a near-miss is a question about grouping recordings into songs)

**Corrected name**:
The name SetLedger gives a set's playlist when the playlist's own name doesn't name the set exactly. The DJ renames the playlist to match in Apple Music, which doesn't let SetLedger rename one.

**Venue spelling**:
Another way a set playlist spells a venue's name, such as a typo or a former name like Double D Rock for DD Rock. The DJ says which venue it is, and SetLedger remembers it, so a playlist still carrying it is recognised.
_Avoid_: Alias

**Theme spelling**:
Another way a set playlist spells a theme, such as Xmass for Xmas. The DJ says which theme it is, and SetLedger remembers it, as it does a venue spelling.
_Avoid_: Alias

**Duplicate set**:
Two sets, or a set and an incoming one, for the same venue and set date. Only the DJ decides which one is right.

**Recording**:
One specific version of a song, such as the radio edit, the extended mix or a remaster.
_Avoid_: Version, mix (as names for this concept)

**Preferred recording**:
The recording of a song the DJ has chosen to use wherever the song appears, so the song looks the same in every set.
_Avoid_: Canonical version, preferred version, main version

**Kept recording**:
The recording a set holds in place of its song's preferred recording, because the DJ chose to keep it, for example a much longer mix.
_Avoid_: Override, exception

**Liked Song**:
A recording the DJ has saved to their Liked Songs in Spotify.

**Release**:
Where a recording was put out: an album, an EP, a single or a compilation such as a greatest hits. One recording can be on several releases. Under 30 minutes, a release of one to three tracks is a single, unless one of its tracks runs 10 minutes or more, which makes it an EP, and one of four to six tracks is an EP. Anything longer, or with seven or more tracks, is an album.
_Avoid_: Album (as the general word)

**Song**:
A piece of music by particular artists, grouping every recording of it, remixes and re-recordings included. A cover, a live version or an acoustic version is a separate song.
_Avoid_: Tune

**Version suffix**:
The end of a recording's title, after ` - ` or in brackets, naming another recording of the same song, such as "Remastered", "Radio Edit" or "Extended Mix". Recordings with the same artists and the same title once these are removed are one song, grouped without asking, unless the DJ's answers have left them in different songs. A suffix marking a live, acoustic or unplugged recording, a demo, an instrumental, a karaoke or an a cappella version isn't one.

**Near-miss**:
Two recordings that only the DJ can say are one song: either they have the same lead artist, are marked live, acoustic or unplugged alike, and have nearly the same title, or they'd be one song by their version suffixes but the DJ's earlier answers left them in different songs. SetLedger asks about them in batches and remembers the answers.
_Avoid_: Odd name (an odd name is a question about a playlist's name)

**Kept apart**:
Two recordings the DJ has said are of different songs, by answering a near-miss or undoing a grouping. They're never in one song, unless the DJ later links one, a local file, to the other's song, or they turn out to be the same recording.

**Open question**:
Something only the DJ can decide, such as an odd name, a duplicate set or a near-miss, that an import or sync leaves until they answer. What depends on it waits, and it's asked again next time.
_Avoid_: Pending question, prompt

**Lead artist**:
The first artist credited on a recording. Only the one-artist-per-set rule and near-misses use it. Everywhere else, all of a track's artists count equally.

**Request**:
A song a guest asks for during a set. Requests are played, so they end up in the performed set, but they aren't recorded as requests.

**Repeat**:
A song in a planned set that is also in one of the venue's eight most recent performed sets, in an earlier planned set there, or, for a themed set, in that venue's previous sets with the same theme (two by default).

**Fresh**:
A song not played recently at any venue. The longer since it was last played, the fresher it is.

**Play**:
One time a song was played in a performed set, whichever of its recordings it was. A song played twice in one set is two plays. It's a play for every artist credited on the song.
_Avoid_: Listen, stream

**Unplayed**:
A song the DJ has never played in any set, however old it is. One in a planned set is unplayed until that set is performed.
_Avoid_: New (ambiguous: say unplayed or new release)

**New release**:
A song first released recently, by the earliest release of any of its recordings, so an old song on a new compilation isn't one.
_Avoid_: New

**Rediscovery**:
A fresh song the DJ has played before. The longer since it was last played at any venue, the better a rediscovery it is.

**Mainstream**:
A song widely known to the public, by how many people listen to it overall.
_Avoid_: Hit, popular (when what you mean is popular with your crowd)

**Deep cut**:
A song that isn't one of its artist's hits, by how many people listen to it compared with that artist's best-known song. A cult band's biggest song is neither mainstream nor a deep cut.

**Artist**:
A performer credited on recordings, known to SetLedger as one artist whichever provider credits them. Two bands with the same name are different artists.

**Stand-in**:
Another recording of a song with no preferred recording, which replaces, in a set's Spotify playlist, a recording Spotify no longer has. The set still records the original as played.

**No longer available**:
A track Spotify no longer has, of a song with no preferred recording, which the DJ has marked as having no stand-in. It stays in the set as played.

**Unknown track**:
A position in a set whose recording the provider no longer has and SetLedger never knew, such as an unavailable item kept when a set is imported.

**Archive**:
Every performed set, kept as a trusted record of the songs played, in the order they were played. Where a song has a preferred recording, the set shows that recording, not necessarily the one played.
_Avoid_: History (as a name for the store)

**Provider**:
A music service or piece of DJ software that SetLedger gets sets from. Apple Music is the only one.
_Avoid_: Source, platform, integration

### Track lists

**Playlist**:
A playlist in the DJ's own library at the provider, found by its exact name. Two can have the same name.

**Item**:
One entry in a playlist, in playlist order: a track, an episode, an unavailable item or a music video.
_Avoid_: Entry, song

**Track**:
A music item with a title and one or more artists, at its place in a playlist or set. It plays one recording. Local files count as tracks.

**Local file**:
A track from the DJ's own files rather than the provider's catalogue. It's its own recording, and only the DJ can link it to a song. A track whose provider ID is merely unknown isn't one.

**Episode**:
A podcast episode in a playlist. Episodes are left out of the track list. On import, the DJ is asked about each one in a set playlist: if it's part of the set, its position is kept in the archive as an episode, with its title; if it's a mistake, it's left out; if they leave it for later, the set waits for the next import.

**Unavailable item**:
An item the provider returns without a title, so there's nothing to show for it. A track the provider's catalogue no longer has, but whose title is still known, isn't one. Left out of the track list. On import, the DJ is asked whether they'll replace it in the playlist: if so, the set waits for the next import; if not, its position is kept in the archive as an unknown track, and the import reports it.

**Music video**:
A music video in a playlist, in place of a song. Left out of the track list, with a note giving its position. On import, a set playlist that holds one is left out, and the summary gives each one's position, for the DJ to swap in the song before the next import.

**Artists**:
Every named artist credited on a track, in the provider's order, joined with `, `. A local file's artist can have no name, and is left out.
_Avoid_: Main artist, primary artist

**Now-playing line**:
The rich-text line shown for one track: the music-notes sprite, a bold yellow `NOW PLAYING`, a bullet, then the artists and title in pink, separated by an em dash, or the title alone when a track has no named artists. Always one line. The artists and title are shown literally, never read as tags, and line breaks in them show as spaces.

**Track list**:
The now-playing lines for every track in a playlist, one per line, in playlist order.
_Avoid_: Formatted list, setlist
