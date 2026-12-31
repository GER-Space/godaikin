# Changelog

## 0.9.0

- Renamed the integration to **GO DAIKIN Local** (domain `godaikin_local`), so it no longer clashes with the other GO DAIKIN integrations. It does not take over entries set up with them.
- Added a **Mould-proof** switch (off by default). When on, turning the unit off from Home Assistant while it cools or dries first runs the fan at its lowest speed for an hour. The duration is adjustable under *Configure*.
- Optionally (off by default), the run also starts after the remote or the app turned the unit off. The unit then switches itself back on in fan mode.
- Mould-proof ignores the unit's own Coil clean program when **Cloud sensors** is enabled.
- Added an **Eco+** switch for units that support it, available while the unit is on. It needs **Cloud sensors**.
- Added an **Automatic coil clean** switch for units that can dry themselves after each shutdown. It needs **Cloud sensors**.
- Added a **Running hours** sensor and a **Reset running hours** button, for a filter cleaning reminder.
- Units whose Wi-Fi module address starts with `08:9B:27` are discovered automatically.
- The mould-proof run is simulated by Home Assistant over the LAN, and tested only against a simulated unit so far.

## 0.8.2

- Keep showing the selected five-speed fan mode when the local adapter omits `Set_FanExtend`. 0.8.1 showed it as unknown until the next cloud poll, or permanently without **Cloud sensors**.
- A recent matching cloud reading still takes precedence, and the remembered speed is dropped when the unit reports a different primary fan code. The speed is unknown after a restart until it is set or read exactly.

## 0.8.1

- Fixed five-speed readback when the local adapter omits `Set_FanExtend`. With **Cloud sensors** enabled, Home Assistant uses a recent cloud reading when its primary fan code matches the local code.
- Leave ambiguous fan speeds unknown when a matching cloud reading is unavailable. Commands still go directly to the unit over the LAN.
- Verified on a V1.2.4 adapter that cloud status distinguishes speeds 1 and 2 and speeds 4 and 5. Added automated coverage for ambiguous readback and local control during a cloud outage.

## Earlier releases

See the [upstream release history](https://github.com/smurmann/godaikin/releases).
