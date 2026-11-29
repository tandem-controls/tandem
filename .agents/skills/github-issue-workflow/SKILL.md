---
name: github-issue-workflow
description: >-
  Manages the GitHub Issue, Milestone, and Pull Request lifecycle for Tandem
  Controls tasks and parent Features. Use whenever starting a task, opening a
  PR, or when the user notifies that a PR has been closed/merged.
---

# GitHub Issue & PR Lifecycle Workflow

Follow this procedure for every **Task** (and its parent **Feature**, if any) in `tandem-controls/tandem`.

GitHub Project board statuses (`Ready` / `In progress` / `In review` / `Done`) are handled automatically by GitHub workflows or manually by the maintainer — agents do not move Project board cards.

## 1. Taking a Task

1. **Assign the task** to `Bibi2424` (and assign the parent Feature if not already assigned).
2. **Check the target Milestone** (see [Section 5](#5-release-milestones)) and ensure the Task is assigned to its release Milestone.
3. **Check for a parent Feature** using `issue_read` (`method: "get_parent"`).

## 2. Starting Work

1. Create a dedicated topic branch from `main` (never commit directly to `main`).

## 3. Opening a Pull Request

1. **Verify before PR:** Ensure unit tests and affected builds pass, and any hardware-only modifications are verified on physical hardware first (unless the human specifies otherwise).
2. **Ask permission** before committing, pushing, or opening the PR.
3. Open the PR against `main` using `Closes #<task>` and `Part of #<feature>` (if applicable).
   - Do **not** merge the PR unless explicitly requested.

## 4. After the PR is Closed / Merged

A human closes/merges the PR and notifies the agent. Once notified:

1. Sync local `main` (`git checkout main && git pull --ff-only && git fetch --prune`) and delete the merged local topic branch.
2. Check the **parent Feature** (if any) for remaining open sub-issues using `issue_read` (`method: "get_sub_issues"`):
   - **No remaining open tasks:** **Ask the user** whether the parent Feature issue itself should be closed.

## 5. Release Milestones

- **Single source of truth:** Native GitHub **Milestones** track release and post-1.0 feature targeting and feed GitHub Projects v2's built-in `Milestone` grouping (do not add `release:*` labels). Pre-1.0 and `v1.0.0` use SemVer release milestones (`v0.1.0-alpha`, `v0.2.0-alpha`, `v0.3.0-beta`, `v1.0.0`), while post-1.0 work uses unversioned feature milestones (`Output Device Profiles`, `Node Graph & Dual-Stick Engine`) until release ordering is decided.
- **What gets a Milestone:**
  - Assign Milestones to **Tasks** and **Bugs**.
  - Leave multi-release umbrella **Features** (`#2`, `#6`, `#7`, `#8`) and Features whose child Tasks carry the Milestone (`#92`, `#98`, `#99`) unmilestoned.
  - For unsplit future **Features** (`#51`, `#64`, `#72`, `#73`), keep a placeholder Milestone on the Feature until it is broken into Tasks — then assign the Milestones to the new Tasks and clear the Feature's Milestone if it spans releases.
- **Tooling:** Assign an existing Milestone via `issue_write` (`milestone` field) or `gh api`; creating or closing Milestones (aligned 1-to-1 with Git tags / GitHub Releases, e.g., archiving `v0.0.0-prototype`) uses `gh api` (`repo` scope).
