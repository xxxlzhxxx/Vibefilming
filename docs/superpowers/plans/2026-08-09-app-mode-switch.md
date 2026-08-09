# App Mode Switch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a top-right switch between the existing short-drama page and the interactive-drama page.

**Architecture:** Keep the short-drama service on port 8764 and the interactive-drama service on port 8790 as independent pages. Render the same two-option navigation in each page, with the current mode marked via `aria-current="page"`.

**Tech Stack:** Python HTML renderers, embedded CSS, `unittest` smoke tests.

## Global Constraints

- Preserve both existing generation workflows and APIs.
- Use two independent pages; switching modes performs normal navigation.
- Place the control at the top-right on desktop and keep it usable on mobile.

---

### Task 1: Short-Drama Mode Switch

**Files:**
- Modify: `film/studio.py`
- Test: `smoke_tests/test_21_studio_and_skill_routing.py`

**Interfaces:**
- Consumes: `render_studio_html() -> str`
- Produces: `.app-mode-switch` navigation with short-drama active and interactive-drama target.

- [x] **Step 1: Write the failing test** asserting both labels, links, and the short-drama `aria-current` marker.
- [x] **Step 2: Run the focused test** and confirm it fails because the navigation is absent.
- [x] **Step 3: Add the top-right segmented navigation** to the studio workspace header with responsive CSS.
- [x] **Step 4: Run the focused test** and confirm it passes.

### Task 2: Interactive-Drama Mode Switch

**Files:**
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_23_interactive_runtime.py`

**Interfaces:**
- Consumes: `render_runtime_html() -> str`
- Produces: `.app-mode-switch` navigation in launcher and player views with interactive-drama active.

- [x] **Step 1: Write the failing test** asserting launcher/player switches, links, and the interactive-drama `aria-current` marker.
- [x] **Step 2: Run the focused test** and confirm it fails because the navigation is absent.
- [x] **Step 3: Add segmented navigation** to both interactive page states with responsive CSS.
- [x] **Step 4: Run the focused and full smoke suites**, then verify both pages in desktop and mobile browser viewports.
