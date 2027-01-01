"""What the terminal says about an import: its progress, its summary and where it stopped. It only builds the text."""

from setledger.operations import AskingNearMisses, ImportSummary, Reading
from setledger.text import items_text, one_line, recording_text


def _sets(count: int, kind: str) -> str:
    return f"{count} {kind} set{'' if count == 1 else 's'}"


def _playlists(count: int) -> str:
    return f"{count} set playlist{'' if count == 1 else 's'}"


def _counted(count: int, what: str) -> str:
    return f"{count} playlist{'' if count == 1 else 's'} {what}"


def summary_lines(summary: ImportSummary) -> list[str]:
    lines = [f"Imported {_sets(summary.performed, 'performed')} and {_sets(summary.planned, 'planned')}."]
    if summary.already_archived:
        lines.append(f"{_playlists(summary.already_archived)} already in the archive.")
    if summary.unconfirmed_venue:
        lines.append(f"Left out {_playlists(len(summary.unconfirmed_venue))} at a venue name you didn't confirm:")
        lines.extend(f'  "{one_line(name)}"' for name in summary.unconfirmed_venue)
    if summary.changed_since_import:
        lines.append(
            f"Changed since their import: {_playlists(summary.changed_since_import)} in the archive, "
            "kept as imported until syncing picks the changes up."
        )
    if summary.unreadable:
        lines.append(f"Left out {_playlists(len(summary.unreadable))} that couldn't be read, to try again next time:")
        lines.extend(f'  "{one_line(found.name)}": {one_line(found.reason)}' for found in summary.unreadable)
    if summary.with_unknown_tracks:
        lines.append(
            f"Imported {_playlists(len(summary.with_unknown_tracks))} with unknown tracks for items not available on Spotify:"
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.with_unknown_tracks)
    if summary.to_replace:
        lines.append(
            f"Left out {_playlists(len(summary.to_replace))} for you to replace "
            f"{'its' if len(summary.to_replace) == 1 else 'their'} unavailable items, to import next time:"
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.to_replace)
    if summary.with_music_videos:
        lines.append(
            f"Left out {_playlists(len(summary.with_music_videos))} holding music videos. "
            "Swap in the song for each before the next import:"
        )
        lines.extend(
            f'  "{one_line(found.name)}": {items_text(found.positions)}' for found in summary.with_music_videos
        )
    if summary.left_out_as_mistakes:
        lines.append(
            f"Imported {_playlists(len(summary.left_out_as_mistakes))} without the items you said were mistakes, "
            "to take out in Spotify too:"
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.left_out_as_mistakes)
    if summary.songs_twice_for_later:
        lines.append(
            f"Left out {_playlists(len(summary.songs_twice_for_later))} holding a song twice, "
            "to resolve at the next import:"
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.songs_twice_for_later)
    if summary.lead_artists_twice:
        lines.append("Warning: a lead artist more than once in a performed set, perhaps for a request:")
        lines.extend(
            f'  "{one_line(found.name)}": '
            + ("an artist with no name" if found.artist is None else one_line(found.artist))
            for found in summary.lead_artists_twice
        )
    if summary.unreadable_listings:
        count = len(summary.unreadable_listings)
        lines.append(
            f"Skipped {count} playlist{'' if count == 1 else 's'} Spotify sent in an unexpected shape, "
            "so any set playlist among them wasn't imported:"
        )
        lines.extend(
            f"  playlist {entry.position}{'' if entry.name is None else f', "{one_line(entry.name)}"'}: "
            f"{one_line(entry.reason)}"
            for entry in summary.unreadable_listings
        )
    if summary.duplicates:
        lines.append(
            f"Left out {_playlists(len(summary.duplicates))} naming the same set as another, "
            "for you to choose between at the next import:"
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.duplicates)
    if summary.not_chosen:
        one = len(summary.not_chosen) == 1
        lines.append(
            f"Left out {_playlists(len(summary.not_chosen))} you didn't choose for {'its' if one else 'their'} set: "
            f"rename or delete {'it' if one else 'them'} in Spotify."
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.not_chosen)
    if summary.set_already_archived:
        lines.append(
            f"Left out {_playlists(len(summary.set_already_archived))} naming a set already archived from another "
            "playlist: rename or delete it in Spotify."
        )
        lines.extend(f'  "{one_line(name)}"' for name in summary.set_already_archived)
    if summary.unconfirmed_theme:
        lines.append(f"Left out {_playlists(len(summary.unconfirmed_theme))} with a theme you didn't confirm:")
        lines.extend(f'  "{one_line(name)}"' for name in summary.unconfirmed_theme)
    if summary.odd_names_for_later:
        count = len(summary.odd_names_for_later)
        lines.append(f"Left out {_counted(count, 'with an odd name')}, to resolve at the next import:")
        lines.extend(f'  "{one_line(name)}"' for name in summary.odd_names_for_later)
    if summary.corrected:
        lines.append(
            f"Imported {_playlists(len(summary.corrected))} under a corrected name, "
            "to be renamed in Spotify once SetLedger can change playlists:"
        )
        lines.extend(f'  "{one_line(found.name)}" as "{one_line(found.corrected)}"' for found in summary.corrected)
    if summary.grouped:
        one = len(summary.grouped) == 1
        lines.append(
            f"Grouped {len(summary.grouped)} recording{'' if one else 's'} into {'a song' if one else 'songs'} "
            "automatically. To undo a grouping, run its command:"
        )
        lines.extend(
            f'  "{recording_text(found.recording)}" with "{recording_text(found.with_recording)}": '
            f"setledger ungroup {found.recording.id}"
            for found in summary.grouped
        )
    if summary.separated:
        lines.append(
            "Some recordings turned out to be the same as others. That left these as different songs, "
            "as your answers keep them apart:"
        )
        lines.extend(
            f'  "{recording_text(found.recording)}" and "{recording_text(found.from_recording)}"'
            for found in summary.separated
        )
    if summary.near_misses_for_later:
        count = summary.near_misses_for_later
        lines.append(f"Left {count} near-miss{'' if count == 1 else 'es'} for later, to answer at the next import.")
    if summary.overruled:
        count = len(summary.overruled)
        lines.append(
            f"Kept {count} near-miss{'' if count == 1 else 'es'} as two songs, though you said "
            f"{'it was' if count == 1 else 'they were'} one, as your other answers keep them apart:"
        )
        lines.extend(
            f'  "{recording_text(pair.first)}" and "{recording_text(pair.second)}"' for pair in summary.overruled
        )
    skipped = [
        (count, what)
        for count, what in [
            (summary.undated, "with no date"),
            (summary.not_a_set, "you marked as not a set"),
            (summary.not_owned, "you don't own"),
        ]
        if count
    ]
    if skipped:
        # Only the first says what's counted: "1 playlist with no date and 2 you don't own".
        (count, what), *rest = skipped
        *before, last = [_counted(count, what), *(f"{count} {what}" for count, what in rest)]
        lines.append(f"Skipped {', '.join(before)}{' and ' if before else ''}{last}.")
    return lines


def reading_line(now: Reading) -> str:
    return f'Reading set playlist {now.number} of {now.total}: "{one_line(now.name)}"'


def stopped_at(at: Reading | AskingNearMisses) -> str:
    """Where the import stopped, and what the next one does."""
    if isinstance(at, AskingNearMisses):
        return (
            "Stopped at a near-miss: every set playlist is read, and the next import asks about the near-misses left."
        )
    return (
        f'Stopped at set playlist {at.number} of {at.total}, "{one_line(at.name)}": the sets imported before it '
        "are kept, and the next import picks up the rest."
    )
