"""Which recordings are one song: near-misses, undoing a grouping and linking local files."""

import dataclasses
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from setledger import domain
from setledger.storage import Archive, ArchiveReader


@dataclass(frozen=True)
class NearMiss:
    """Two recordings that only the DJ can say are one song: by one lead artist with nearly the same title, or one song
    automatically but left in different songs by the DJ's earlier answers."""

    first: domain.Recording
    second: domain.Recording


NEAR_MISS_BATCH = 10
"""The most near-misses put to the DJ at once."""
_NEAR_MISSES_READ = 100
"""How many near-misses are read at a time to fill a batch."""


class NearMissQueue:
    """The archive's near-misses, to be put to the DJ a few at a time.

    They're found once and read in order. Those an earlier answer settled are left out, as grouping two songs can make
    two near-misses one, or answer one. Each near-miss passed is settled for the rest of the import, since songs only
    grow and answers stay, so the next batch starts where the last stopped.
    """

    def __init__(self, archive: Archive) -> None:
        self._archive = archive
        self._pending = deque(archive.near_misses())
        self._later_pairs: set[tuple[int, int]] = set()
        """The recordings of each near-miss left for later, so it isn't asked about again in this import."""
        self.later_songs: set[frozenset[int]] = set()
        """The songs, as they are now, of the near-misses left for later that are still to be answered."""

    def next_batch(self) -> list[NearMiss]:
        """The next near-misses still to be answered. None are left when it's empty."""
        batch: list[NearMiss] = []
        asked: set[frozenset[int]] = set()
        pending = tuple(self._pending)
        for start in range(0, len(pending), _NEAR_MISSES_READ):
            chunk = pending[start : start + _NEAR_MISSES_READ]
            songs, apart = self._archive.songs(recording.id for pair in chunk for recording in pair)
            for first, second in chunk:
                if len(batch) == NEAR_MISS_BATCH:
                    return batch
                self._pending.popleft()
                pair = frozenset({songs[first.id], songs[second.id]})
                if len(pair) == 2 and pair not in apart and pair not in self.later_songs and pair not in asked:
                    asked.add(pair)
                    batch.append(
                        NearMiss(
                            dataclasses.replace(first, song=songs[first.id]),
                            dataclasses.replace(second, song=songs[second.id]),
                        )
                    )
        return batch

    def answer(self, batch: list[NearMiss], given: Sequence[bool | None]) -> list[NearMiss]:
        """Keep the DJ's answers. Those they said were one song, left as two because other answers keep them apart."""
        answers = tuple(given)
        if len(answers) != len(batch):
            raise ValueError(f"{len(answers)} answers for {len(batch)} near-misses")
        paired = [(pair, answers[at]) for at, pair in enumerate(batch)]
        refused = set(
            self._archive.answer_near_misses(
                (pair.first.id, pair.second.id, answer) for pair, answer in paired if answer is not None
            )
        )
        self._later_pairs.update((pair.first.id, pair.second.id) for pair, answer in paired if answer is None)
        # Only grouping changes songs. Without it, the songs of near-misses newly left for later are as they were asked.
        if any(answers):
            self._find_later_songs()
        else:
            self.later_songs.update(
                frozenset({pair.first.song, pair.second.song}) for pair, answer in paired if answer is None
            )
        return [pair for pair, _ in paired if (pair.first.id, pair.second.id) in refused]

    def _find_later_songs(self) -> None:
        """A near-miss left for later is known by its recordings, since grouping can change the songs they're of."""
        songs, apart = self._archive.songs(recording for pair in self._later_pairs for recording in pair)
        self.later_songs = {
            pair
            for first, second in self._later_pairs
            if len(pair := frozenset({songs[first], songs[second]})) == 2 and pair not in apart
        }


@dataclass(frozen=True)
class Ungrouped:
    """What undoing a grouping did."""

    recording: domain.Recording
    """The recording, as it is now."""
    was_grouped: bool
    """Whether it was in a song with other recordings. If not, nothing changed."""


def recordings_of_its_song(archive: ArchiveReader, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
    """A recording, and the other recordings of its song by identity, for the DJ to see before undoing a grouping.

    A recording the archive doesn't hold is refused with RecordingNotFound.
    """
    return archive.recordings_of_its_song(recording)


def ungroup(archive: Archive, recording: int) -> Ungrouped:
    """Undo a grouping: make the recording its own song, never again to be grouped automatically with the song it
    was in.

    The archive is backed up first, since nothing else undoes it, unless the recording is its own song already. A
    recording the archive doesn't hold is refused with RecordingNotFound. While something else is changing the archive,
    it's refused with ArchiveInUse.
    """
    with archive.hold():
        if archive.recordings_of_its_song(recording)[1]:
            archive.backup()
        return Ungrouped(*archive.ungroup(recording))


def link_local_file(archive: Archive, recording: int, song: int) -> None:
    """Make a local file a recording of a song, so it counts as that song. If the DJ had kept it apart from any of the
    song's recordings, this newer answer replaces that one.

    A recording that isn't a local file is refused with a ValueError, and one the archive doesn't hold with
    RecordingNotFound. A song the archive doesn't hold is refused with SongNotFound.

    The archive is backed up first, since ungrouping the file doesn't bring back an answer the link replaced, unless the
    file is of that song already. While something else is changing the archive, it's refused with ArchiveInUse.
    """
    with archive.hold():
        # This also refuses what can't be linked, before any backup.
        if not archive.is_linked(recording, song):
            archive.backup()
            archive.link_local_file(recording, song)
