"""The output a Fab layer is drawn for.

Altium resolves some PCB special strings only when it writes an output
(ADDevelop 26.10.1.6). A layer
drawn with a ``PcbFabOutputStrings`` draws them with its values; without
one it draws the view's ``default_output_strings``, and a string neither
gives is drawn as written, with an info ``special_string_at_output``.
The context feeds only the special strings; writers stay lowerings of the
items.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

# What Altium's IPC-2581 writes for the two name strings: it does not
# interpret them, and draws Altium's message instead.
IPC2581_PLOT_FILE_NAME = "Plot_File_Name is not interpreted until output"
IPC2581_PRINTOUT_NAME = "Printout_Name is not interpreted until output"
# What Altium's Gerber and IPC-2581 write for `.Print_Scale`: both are drawn
# at full size.
FULL_SIZE_PRINT_SCALE = "SCALE: 1.00"


@dataclass(frozen=True)
class PcbFabOutputStrings:
    """What Altium writes for the special strings it resolves at output.

    - ``plot_file_name``: ``.Plot_File_Name``, the output file's own name
      (a Gerber layer's file, such as ``board.GM5``);
    - ``printout_name``: ``.Printout_Name``, the printout's name (a Gerber
      writes the layer's name, "Top Solder Mask" and "Bottom Solder Mask"
      on the solder mask films: ``BoardInputs.gerber_output_strings``);
    - ``print_date`` and ``print_time``: ``.Print_Date`` and ``.Print_Time``,
      the moment of output in Altium's form (``date_and_time`` makes them);
    - ``print_scale``: ``.Print_Scale``, the output's scale ("SCALE: 1.00"
      for a Gerber or IPC-2581 file, drawn at full size).

    A value left ``None`` leaves its string drawn as written.
    """

    plot_file_name: str | None = None
    printout_name: str | None = None
    print_date: str | None = None
    print_time: str | None = None
    print_scale: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "plot_file_name",
            "printout_name",
            "print_date",
            "print_time",
            "print_scale",
        ):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a string or None")

    @staticmethod
    def date_and_time(moment: datetime) -> tuple[str, str]:
        """``moment`` as Altium writes ``.Print_Date`` and ``.Print_Time``.

        Altium formats them with Windows' short date and long time of the
        machine that writes the output; Altium's references were written
        under English (United States): month/day/year and 12-hour time with
        seconds, unpadded ("11/2/2026", "4:52:33 PM"), the same form its NC
        drill report header and status report carry.
        """

        hour = moment.hour % 12 or 12
        suffix = "AM" if moment.hour < 12 else "PM"
        return (
            f"{moment.month}/{moment.day}/{moment.year}",
            f"{hour}:{moment.minute:02d}:{moment.second:02d} {suffix}",
        )

    @classmethod
    def gerber(
        cls, file_name: str, layer_name: str, moment: datetime | None = None
    ) -> PcbFabOutputStrings:
        """A Gerber layer file: its own file name, the layer's display name
        as the printout name, the moment of output and full size, as
        Altium's Gerber writes them."""

        date, time = cls.date_and_time(moment) if moment else (None, None)
        return cls(file_name, layer_name, date, time, FULL_SIZE_PRINT_SCALE)

    @classmethod
    def of_moment(cls, moment: datetime) -> PcbFabOutputStrings:
        """What any output written at ``moment`` draws for ``.Print_Date``
        and ``.Print_Time``, the other strings left as written: the view's
        strings for a layer no output request names
        (``PcbFabView(default_output_strings=...)``)."""

        date, time = cls.date_and_time(moment)
        return cls(print_date=date, print_time=time)

    @classmethod
    def ipc2581(cls, moment: datetime | None = None) -> PcbFabOutputStrings:
        """An IPC-2581 file: Altium leaves the two name strings uninterpreted
        and draws Altium's message for each, and writes the moment of output
        and full size."""

        date, time = cls.date_and_time(moment) if moment else (None, None)
        return cls(
            IPC2581_PLOT_FILE_NAME,
            IPC2581_PRINTOUT_NAME,
            date,
            time,
            FULL_SIZE_PRINT_SCALE,
        )

    def special_strings(self) -> dict[str, str]:
        """The values, keyed in lower case without the dot, as project
        parameters are."""

        values = {
            "plot_file_name": self.plot_file_name,
            "printout_name": self.printout_name,
            "print_date": self.print_date,
            "print_time": self.print_time,
            "print_scale": self.print_scale,
        }
        return {key: value for key, value in values.items() if value is not None}
