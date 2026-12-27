---
name: demo
description: Run the app in the dev box, publish it for the user and look at it with a real browser (screenshots on desktop and phone, console errors). Use whenever there is something to show, and to verify UI work.
---

# Demo and visual check

1. Build first when the dev server would hide errors (`npm run build` catches type and route errors).
2. Start it with the `demo` tool: `command` is how the project runs (e.g. `npm run dev -- -H 0.0.0.0 -p 3000`
   or `npm start` after a build), `port` where it listens. It must bind 0.0.0.0. Seed the database first if the
   app needs data.
3. If `demo` reports an error, read the log it returns, fix, try again.
4. `screenshot` each main page: desktop (1366x860) and phone (375x812, full_page for long pages). Look at them
   for real: layout, alignment, empty or broken areas, text that overflows, fonts, contrast, copy. The tool also
   returns JavaScript errors: zero is the target.
5. For flows (login, create, edit), check them with commands too (e.g. `curl` with a cookie jar against the
   app inside the box, or a small Playwright script with `npx playwright` if the project has it) and verify the
   data changed.
6. Leave the demo running at the end: the user opens the URL from the delivery card.
