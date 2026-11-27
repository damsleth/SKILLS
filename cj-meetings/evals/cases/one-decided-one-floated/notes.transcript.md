<!-- teams-captions, started 2026-03-02 14:00 -->

**14:01 Nordmann, Kari:** We need to land the database question today. Postgres or stay on the document store?
**14:02 Nordmann, Ola:** Postgres. The reporting queries are what hurt us and they are relational.
**14:03 Example, Alice:** We support both, but our own tooling is better tested on Postgres.
**14:04 Nordmann, Kari:** Then I am deciding: we go with Postgres. Any objections?
**14:04 Nordmann, Ola:** None.
**14:04 Example, Alice:** No objections.
**14:05 Nordmann, Kari:** Good, Postgres it is.
**14:06 Nordmann, Ola:** One more thing, maybe we should drop the nightly CSV export at the same time. Nobody reads it I think.
**14:07 Example, Alice:** Finance might. I honestly do not know.
**14:07 Nordmann, Kari:** Hm. Could be worth it. Let us see.
**14:08 Nordmann, Ola:** I will set up the Postgres instance in test this week.
