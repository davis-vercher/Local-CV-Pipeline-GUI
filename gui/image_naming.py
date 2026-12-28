"""Monotonic project-lifetime filename allocation."""
from image_paths import inventory, MAX_SEQUENCE, STANDARD_NAME


def occupied_names(root, cancel=None):
    return {path.name.casefold() for path, _, _ in inventory(root, cancel)}


def capacity(root, next_sequence, cancel=None):
    return available_capacity(occupied_names(root, cancel), next_sequence)


def available_capacity(occupied, next_sequence):
    unavailable = set()
    for name in occupied:
        # Occupancy comparison is insensitive even though assigned names are strict.
        match = STANDARD_NAME.fullmatch(name[:3].upper() + name[3:])
        if match and next_sequence <= int(match[1]) <= MAX_SEQUENCE:
            unavailable.add(int(match[1]))
    return MAX_SEQUENCE - next_sequence + 1 - len(unavailable)


def allocate(root, state, cancel=None):
    return allocate_from_names(occupied_names(root, cancel), state)


def allocate_from_names(names, state):
    while state.next_filename_sequence <= MAX_SEQUENCE:
        name = f'IMG{state.next_filename_sequence:07d}.jpg'
        state.next_filename_sequence += 1
        if name.casefold() not in names:
            return name
    raise ValueError('Project filename namespace is exhausted (IMG9999999.jpg).')
