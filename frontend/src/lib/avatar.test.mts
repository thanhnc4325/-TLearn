// Run with: node --test src/lib/avatar.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { getInitials, hasAvatarPhoto, getAvatarRoleStyle, getAvatarLabel, AVATAR_FALLBACK_INITIALS } from "./avatar.ts";

test("two or more words: first letter of the first and the last word", () => {
  assert.equal(getInitials("Học viên Thử nghiệm"), "HT");
  assert.equal(getInitials("Nguyễn Văn An"), "NA");
  assert.equal(getInitials("Trần Thị Bình"), "TB");
  assert.equal(getInitials("Teacher Demo"), "TD");
  assert.equal(getInitials("Admin TLearn"), "AT");
});

test("lower-case words continue the previous capitalised word; all lower case uses every word", () => {
  assert.equal(getInitials("Học viên Thử nghiệm"), "HT");
  assert.equal(getInitials("Giáo viên Demo"), "GD");
  assert.equal(getInitials("nguyễn văn an"), "NA");
  assert.equal(getInitials("học viên thử nghiệm"), "HN");
  assert.equal(getInitials("Nguyễn văn an"), "NA"); // only one capital: every word counts
});

test("Vietnamese letters keep their diacritics and are upper-cased", () => {
  assert.equal(getInitials("đặng ánh"), "ĐÁ");
  assert.equal(getInitials("Ông Ưng Ẩn"), "ÔẨ");
  // Decomposed (NFD) input gives the same result as composed (NFC) input.
  assert.equal(getInitials("Đỗ Ước".normalize("NFD")), "ĐƯ");
  assert.equal(getInitials("ư"), "Ư");
});

test("one word: up to two letters", () => {
  assert.equal(getInitials("Thành"), "TH");
  assert.equal(getInitials("admin"), "AD");
  assert.equal(getInitials("Ý"), "Ý");
});

test("extra whitespace and punctuation are ignored", () => {
  assert.equal(getInitials("   Nguyễn    Văn\tAn  "), "NA");
  assert.equal(getInitials("(Thanh) - Nguyễn"), "TN");
  assert.equal(getInitials("O'Neil Smith"), "OS");
});

test("empty, null, undefined or letterless names fall back to U", () => {
  assert.equal(AVATAR_FALLBACK_INITIALS, "U");
  for (const v of ["", "   ", "---", "!!", null, undefined]) assert.equal(getInitials(v), "U", String(v));
  // @ts-expect-error a wrong runtime type must not throw
  assert.equal(getInitials(42), "U");
});

test("an uploaded photo is used only when the URL is non-empty", () => {
  assert.equal(hasAvatarPhoto("https://cdn.example.com/a.png"), true);
  assert.equal(hasAvatarPhoto("/uploads/a.png"), true);
  for (const v of ["", "  ", null, undefined]) assert.equal(hasAvatarPhoto(v), false);
});

test("role colours: student blue, teacher teal, admin purple, unknown neutral", () => {
  assert.match(getAvatarRoleStyle("student").className, /\bbg-sky-100\b/);
  assert.match(getAvatarRoleStyle("teacher").className, /\bbg-teal-100\b/);
  assert.match(getAvatarRoleStyle("admin").className, /\bbg-violet-100\b/);
  assert.match(getAvatarRoleStyle("other").className, /\bbg-slate-100\b/);
  assert.match(getAvatarRoleStyle(undefined).className, /\bbg-slate-100\b/);
  assert.match(getAvatarRoleStyle("toString").className, /\bbg-slate-100\b/);
  // Dark text on a soft background in every case.
  for (const r of ["student", "teacher", "admin", "x"]) assert.match(getAvatarRoleStyle(r).className, /\btext-\w+-[78]00\b/);
});

test("the role is in the accessible label, not only in the colour", () => {
  assert.equal(getAvatarLabel("Nguyễn Văn An", "student"), "Nguyễn Văn An (Học viên)");
  assert.equal(getAvatarLabel("Teacher Demo", "teacher"), "Teacher Demo (Giáo viên)");
  assert.equal(getAvatarLabel("Admin TLearn", "admin"), "Admin TLearn (Quản trị viên)");
  assert.equal(getAvatarLabel("", undefined), "Người dùng");
  assert.equal(getAvatarLabel(null, "student"), "Người dùng (Học viên)");
});
