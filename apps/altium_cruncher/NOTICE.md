# Third-party attribution

Altium Monkey uses font technology developed by the FreeType Team
(https://www.freetype.org/).

The Rust text renderer's portable synthetic-style outline implementation is
based in part on FreeType 2.13.3. Original portions are copyright (C)
1996-2024 David Turner, Robert Wilhelm, and Werner Lemberg. All rights
reserved. These portions are used under the FreeType License; see
licenses/freetype/FTL.TXT.

Altium Monkey bundles the fonts Arimo, Tinos and Cousine (Google Fonts),
which stand in for Arial, Times New Roman and Courier New and the other
Windows fonts on a machine without them: the Python package ships them as
package data, and native builds of the Rust libraries and of Altium Cruncher
carry them built in. They are used under the SIL Open Font License,
Version 1.1; see licenses/arimo/OFL.txt, licenses/tinos/OFL.txt and
licenses/cousine/OFL.txt.

The Rust translation preserves analytic outlines and applies a contour-only
emboldening and obliquing policy. Combined styles embolden before obliquing.
It retains Altium Monkey's existing shaping advances
and source placement. Original FreeType source files are not modified.
