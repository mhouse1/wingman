# ADR 249 — The Terrain Service Runs Wherever Its Map Data Is

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-22 | 1.10.0          |

## Decision

The terrain service ([Design 020](../hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md))
now starts on any host that has its map data on disk. Before, it started only on the host named
`veda`.

- **D1. The gate checks for data, not the hostname.** `_terrain_service_config` in
  `wingman/main.py` turns the service off only when no map in `terrain_service.maps` has both its
  minimap and its height file on disk. `machine_card.terrain_maps` does the same check, so the
  machine card names the maps that flew.
- **D2. The log line names the cause.** On a host with `terrain_service.enabled` on and no data,
  the log reads `Terrain mapping disabled on <host>: no map data on disk (ADR 249)`. This replaces
  `map data is VEDA-only`.

The hostname gate stood in for a data check, because only VEDA had the data
(`test_screenshots/terrain/`, about 757 MB, untracked). The fleet deploy
([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md) Phase 1b) now copies that data to
each peer. A peer that has the data should fly the configuration VEDA flies, or a comparison
between the hosts measures the configuration instead of the machine.

## Consequences

- **VEDA:** nothing changes. Its data is present, so the service runs as before.
- **A clone or a CI run without the data:** nothing changes. The service stays off, as it was on
  every host other than VEDA.
- **A fleet peer:** the service stays off until the first deploy delivers the data. From its next
  session start it runs, with everything the service drives:
  - the `TERRAIN:` shadow lines;
  - the map warning and its trial ([ADR 174](174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md),
    [ADR 223](223-the-map-warning-trial-moves-its-share-on-score.md));
  - the steer guard ([ADR 176](176-the-chase-asks-the-map-before-it-dives-or-turns.md));
  - the overhang way out ([ADR 232](232-under-an-overhang-the-climb-flies-the-way-out-in-half-the-rounds.md));
  - the flight state that the service's fixes anchor
    ([ADR 240](240-the-flight-state-is-carried-forward-on-every-picture-in-shadow.md)).

  This changes how a peer flies. It is the change Design 023 Phase 1b asks for.
- **A host with only some maps:** the service runs. A map without data reads as no map, as it
  already did on VEDA for a map whose files failed to load.
- **Learned data stays VEDA's.** A peer flies VEDA's trial shares and airspace records, which the
  deploy copies. `trial-shares` and `airspace-build` skip on a peer (Design 023), so a peer does
  not learn its own copies from half the rounds.

## Validation

1. `tests/test_fleet_wiring.py`: the service runs with both files of a map present, and is off
   with one missing or with no maps at all.
2. On VEDA, the first session after this change logs `TERRAIN:` lines as before.
3. On a peer, after its first deploy: its next session logs `TERRAIN:` lines, and its machine card
   lists the same `terrain_maps` as VEDA's (the dashboard's Fleet parity panel).
