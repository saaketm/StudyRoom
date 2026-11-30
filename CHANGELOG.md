# Changelog

All notable changes to StudyRoom. Dates are DD/MM/YYYY.

## 1.1.0 – 30/11/2026

### Added
- **Journal** tab: one note per day in an Apple-Notes-style list (every day, newest first, grouped by
  month, with previews). Any day can be written on, including future days via the calendar button.
  Formatting toolbar and shortcuts (bold, italic, strikethrough, headings, bullet lists, clickable
  checklists), automatic saving, search, word count, and each day's study time and deadlines shown under
  the date. Notes are stored as Markdown files in `journal/` and included in the daily backups.

## 1.0.1 – 24/11/2026

### Fixed
- **Crash when opening a task or deadline.** Clicking a task in the To-do list, or a deadline in the
  Calendar's day / Upcoming / Completed lists, could crash the app instead of opening the editor
  (the click handler re-triggered itself in a loop). Clicking an item now opens its editor, where it
  can be rescheduled, edited or deleted.
- **Double-clicking a day in the Calendar did nothing.** The first click redrew the whole month, so the
  second click never registered as a double-click. Double-clicking an empty part of a day now adds a
  deadline on that day.

### Added
- Double-clicking a deadline's coloured chip in the Calendar grid opens that deadline for editing.

## 1.0.0 – 18/11/2026

- First public release: subject-based study timer (count-up and countdown), all-time history with charts,
  to-do list and deadline calendar, themes, optional top-bar timer.
