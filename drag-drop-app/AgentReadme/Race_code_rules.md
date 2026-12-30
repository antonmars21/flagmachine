
get sailwave codes from here "C:\Users\anton\flagmachine\drag-drop-app\documents\Project description.docx"
also check https://sailwave.com/help-faq or "C:\Users\anton\flagmachine\drag-drop-app\Sailwave_User_Guide-2025 V16.pdf"

only work with this combination
example RaceNo	Fleet	Boat	Class	SailNo	Club	HelmName	Start	Finish	Elapsed	Code

1	3	P Class		P Class	P-729	HYC	Melissa Dentice	2026-10-31T15:04:35	2026-10-31T15:20:02	15:27.1	
2	3	P Class		P Class	P-146	HYC	Zoe Moran	2026-10-31T15:04:35	2026-10-31T15:21:02	15:28.0	
3	P Class		P Class	P-504	HYC	Benjamin Dawson				DNS
4	4	P Class		P Class	P-504	HYC	Benjamin Dawson				DNS
5	4	P Class		P Class	P-937	RYC,HYC,TYPBC	Charlie Livernois	2026-10-31T15:32:37			DNF


The scorer enters the sailor - sailor exists on the sattion grid - the sailor is expected to sail.
The Sailor has 1 or more laps, no finish time - DNF
The Sailor has no start time   - DNS
more rule when we have more options in later versions

CLARIFIED 2026-12-30 (RO, after Points-series export test): the code is decided
by finish time + RECORDED laps, start time no longer gates it:
- Finished (finish time set)                - blank code
- No finish, 1 or more recorded laps        - DNF
- No finish, 0 recorded laps                - DNS (signed on but did not start)
Automatic codes (blank/DNS/DNF) are always recomputed at export so rule changes
never leave stale values; a stored code outside that set (e.g. DSQ marked by the
RO) is respected. Applies to _update_sailor_code (stored codes) and the export
compute_code fallback identically.