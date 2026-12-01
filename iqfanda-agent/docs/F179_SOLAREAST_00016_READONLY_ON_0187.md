# F179 R1 – SolarEast 00016, isolated driver on cumulative Agent 0.1.187

2026-12-01. Development branch only; NOT a release, NOT installable as a new 187 image, no production deployment.

Base: 7d0dfbcfccbea0dbe307f008481e7e3977822427 (main 0.1.187, merged PR #58). New files only, no modifications to prior runtime/config/manifest/version or existing tests. The cumulative release contract requires actual legacy regression and version coordination before any merge/release.

Profile: solareast_12kw_230v_1ph_prototype_v1; 12 kW thermal rating, 230 V single phase, user declared. Exact manufacturer model, firmware, register scaling and live identity still unverified. Historical BLN-018TE3 map V1.44 and identity [446,0,1,143] are provisional references, not proof of the new physical unit.

One-shot diagnostic only: communication/solareast_readonly.py. It is not imported by the worker/heartbeat, has no auto-poll or command route, no register writes, no control, no fallback. Checks exact 00016 serial/UUID/site/profile/FTDI and explicit local exclusive ownership; uses existing in-process shared Modbus lock. The in-process lock cannot exclude a separate HA add-on/master; actual exclusive ownership must be verified before wiring the module to an authorized caller. FC03 only: four identity words at 0x0360, two rounds of seven known candidate addresses, four identity words again. Any invalid word/response/identity or partial read is not a successful probe. RAW only, no inferred actual temperature or control. Pilot scope must not become the permanent universal catalog mechanism.

Local Python simulated tests: 17/17 passed, exact Git blob hashes checked against tested files. No physical I/O, no full 187 regression suite or ARM64 build executed in this step. No changes to the existing agent deployment or cloud/frontend. Git addition does not make the code reachable on 00016.

Next gate: F178 actual local terminal output (user supplied the command file, not execution result) or a separately authorized and tested 00016-only diagnostic bridge on a coordinated cumulative candidate. Verify hardware/nameplate and bus ownership before physical reads, then implement typed measurements, local polling, and existing authorized admin/client HPT-02 data binding. Frontend F176 production parity remains a separate unresolved gate; do not activate a stale bundle.
