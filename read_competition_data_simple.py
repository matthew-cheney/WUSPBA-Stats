import re
import sys
from pathlib import Path

import pandas as pd
import tabula
from pypdf import PdfReader

# This version processes a single pdf, and is untested on other examples

# ============================================================
# Configuration
# ============================================================

INPUT_PDF = "Payson Scottish Festival.pdf"
OUTPUT_CSV = "payson_scottish_festival_results.csv"


# ============================================================
# Basic utilities
# ============================================================

def clean_text(value):
    """Normalize whitespace in text extracted from the PDF."""

    if value is None or pd.isna(value):
        return ""

    return re.sub(r"\s+", " ", str(value)).strip()


def is_integer(value):
    """Return True if value is an integer."""

    value = clean_text(value)

    return bool(re.fullmatch(r"\d+", value))


def is_placing(value):
    """Return True for values such as 1st, 2nd, 3rd, 4th."""

    value = clean_text(value)

    return bool(
        re.fullmatch(
            r"\d+(?:st|nd|rd|th)",
            value,
            re.IGNORECASE,
        )
    )


# ============================================================
# Read PDF text
# ============================================================

def get_pdf_lines(pdf_path):
    """
    Extract all text from the PDF and return it as normalized
    non-empty lines.
    """

    reader = PdfReader(pdf_path)

    lines = []

    for page in reader.pages:

        text = page.extract_text() or ""

        for line in text.splitlines():

            line = clean_text(line)

            if line:
                lines.append(line)

    return lines


# ============================================================
# Event detection
# ============================================================

EVENT_PATTERN = re.compile(
    r"^Grade\s+(\d+)\s+(.+?)(?:\s+\d{1,2}/\d{1,2}/\d{4})?$",
    re.IGNORECASE,
)


def find_events(lines):
    """
    Find event headings in the PDF.

    Returns a list containing the event name, grade, and
    location of the event heading in the text.
    """

    events = []

    for index, line in enumerate(lines):

        match = EVENT_PATTERN.match(line)

        if not match:
            continue

        events.append({
            "line_index": index,

            "grade_level":
                f"Grade {match.group(1)}",

            "event_name":
                match.group(2).strip(),
        })

    return events


# ============================================================
# Judge extraction
# ============================================================

def find_piping_judge_1(lines, start_index, end_index):
    """
    Find the 'Piping Judge 1' header between two events.

    The PDF represents it as two separate lines:

        Piping
        Judge 1
    """

    for i in range(start_index, end_index - 1):

        if (
            lines[i].lower() == "piping"
            and
            lines[i + 1].lower() == "judge 1"
        ):
            return i

    return None


def extract_judge_names(
    lines,
    event_index,
    next_event_index,
):
    """
    Extract the four judge names.

    In this PDF the structure is:

        Seumas
        Coyne
        Jeff
        Anderson
        Graham
        Brown
        Jamie
        Cuthill
        Piping
        Judge 1

    Therefore the eight lines immediately preceding
    'Piping / Judge 1' are the four judge names.
    """

    header_index = find_piping_judge_1(
        lines,
        event_index + 1,
        next_event_index,
    )

    if header_index is None:

        return {
            "piping_1": None,
            "piping_2": None,
            "drumming": None,
            "ensemble": None,
        }

    # --------------------------------------------------------
    # Take the eight lines immediately before Piping / Judge 1.
    # --------------------------------------------------------

    preceding = lines[
        event_index + 1:header_index
    ]

    # The names are the final eight lines before the header.
    if len(preceding) < 8:

        return {
            "piping_1": None,
            "piping_2": None,
            "drumming": None,
            "ensemble": None,
        }

    name_parts = preceding[-8:]

    names = {
        "piping_1":
            f"{name_parts[0]} {name_parts[1]}",

        "piping_2":
            f"{name_parts[2]} {name_parts[3]}",

        "drumming":
            f"{name_parts[4]} {name_parts[5]}",

        "ensemble":
            f"{name_parts[6]} {name_parts[7]}",
    }

    return names


# ============================================================
# Missing judge-name prompts
# ============================================================

def prompt_for_missing_judges(
    names,
    event_description,
):
    """
    Prompt individually for missing judge names.
    """

    names = dict(names)

    judges = [
        ("piping_1", "Piping Judge 1"),
        ("piping_2", "Piping Judge 2"),
        ("drumming", "Drumming Judge"),
        ("ensemble", "Ensemble Judge"),
    ]

    for key, label in judges:

        if names.get(key):
            continue

        print()
        print(
            f"Could not automatically determine "
            f"{label} for {event_description}."
        )

        while True:

            value = input(
                f"Enter {label} name: "
            ).strip()

            if value:
                names[key] = value
                break

            print("Please enter a name.")

    return names


# ============================================================
# Tabula extraction
# ============================================================

def extract_tables(pdf_path):

    print()
    print("Extracting tables with Tabula...")

    # stream=True works better for this PDF than lattice=True.
    tables = tabula.read_pdf(
        str(pdf_path),

        pages="all",

        multiple_tables=True,

        stream=True,

        guess=True,

        pandas_options={
            "header": None,
        },
    )

    print(
        f"Tabula found {len(tables)} tables."
    )

    return tables


# ============================================================
# Clean Tabula dataframe
# ============================================================

def clean_table(table):

    table = table.copy()

    for column in table.columns:
        table[column] = table[column].map(clean_text)

    # Remove completely blank rows.
    table = table[
        table.apply(
            lambda row: any(
                value != ""
                for value in row
            ),
            axis=1,
        )
    ]

    return table.reset_index(drop=True)


# ============================================================
# Result-row detection
# ============================================================

def parse_result_row(row):
    """
    Parse a Tabula row.

    The PDF result rows look like:

        Wasatch & District Pipe Band G4
        1
        1
        2
        1
        5
        1st
        3

    We identify the row by finding:

        4 judge scores
        total score
        placing
        aggregate points
    """

    values = [
        clean_text(value)
        for value in row
    ]

    # Remove empty cells.
    values = [
        value
        for value in values
        if value
    ]

    if not values:
        return None

    # --------------------------------------------------------
    # Find the placing.
    # --------------------------------------------------------

    placing_index = None

    for index, value in enumerate(values):

        if is_placing(value):

            placing_index = index
            break

    if placing_index is None:
        return None

    # --------------------------------------------------------
    # Everything before the first numeric value is the band.
    # --------------------------------------------------------

    first_numeric_index = None

    for index, value in enumerate(values):

        if is_integer(value):

            first_numeric_index = index
            break

    if first_numeric_index is None:
        return None

    band = " ".join(
        values[:first_numeric_index]
    ).strip()

    if not band:
        return None

    # --------------------------------------------------------
    # The numeric values before placing are:
    #
    # Judge 1
    # Judge 2
    # Drumming
    # Ensemble
    # Total
    # --------------------------------------------------------

    score_values = [
        value
        for value in values[:placing_index]
        if is_integer(value)
    ]

    if len(score_values) != 5:
        return None

    # --------------------------------------------------------
    # The value after placing is aggregate points.
    # --------------------------------------------------------

    aggregate_points = ""

    if placing_index + 1 < len(values):

        if is_integer(
            values[placing_index + 1]
        ):
            aggregate_points = (
                values[placing_index + 1]
            )

    return {
        "Band": band,

        "Piping Judge 1 Score":
            score_values[0],

        "Piping Judge 2 Score":
            score_values[1],

        "Drumming Judge Score":
            score_values[2],

        "Ensemble Judge Score":
            score_values[3],

        "Total Score":
            score_values[4],

        "Placing":
            values[placing_index],

        "Aggregate Points":
            aggregate_points,
    }


# ============================================================
# Extract one event table
# ============================================================

def extract_event_table(
    table,
    event,
    judge_names,
    table_number,
):

    table = clean_table(table)

    print()
    print("-" * 70)

    print(
        f"Processing table {table_number}: "
        f"{event['grade_level']} - "
        f"{event['event_name']}"
    )

    print(
        f"Tabula returned "
        f"{len(table)} rows x "
        f"{len(table.columns)} columns."
    )

    results = []

    for _, row in table.iterrows():

        parsed = parse_result_row(row)

        if parsed is None:
            continue

        results.append({
            "Event Name":
                event["event_name"],

            "Grade Level":
                event["grade_level"],

            "Band":
                parsed["Band"],

            "Piping Judge 1 Name":
                judge_names["piping_1"],

            "Piping Judge 1 Score":
                parsed[
                    "Piping Judge 1 Score"
                ],

            "Piping Judge 2 Name":
                judge_names["piping_2"],

            "Piping Judge 2 Score":
                parsed[
                    "Piping Judge 2 Score"
                ],

            "Drumming Judge Name":
                judge_names["drumming"],

            "Drumming Judge Score":
                parsed[
                    "Drumming Judge Score"
                ],

            "Ensemble Judge Name":
                judge_names["ensemble"],

            "Ensemble Judge Score":
                parsed[
                    "Ensemble Judge Score"
                ],

            "Total Score":
                parsed["Total Score"],

            "Placing":
                parsed["Placing"],

            "Aggregate Points":
                parsed["Aggregate Points"],
        })

    if not results:

        print()
        print(
            "WARNING: No band result rows "
            "were found in this table."
        )

        print()
        print("Raw Tabula output:")

        print(
            table.to_string(
                index=False,
                header=False,
            )
        )

        return pd.DataFrame()

    result_df = pd.DataFrame(results)

    print(
        f"Extracted {len(result_df)} "
        f"band entries."
    )

    return result_df


# ============================================================
# Main
# ============================================================

def main():

    pdf_path = Path(INPUT_PDF)

    if not pdf_path.exists():

        print(
            f"ERROR: File not found: {pdf_path}"
        )

        sys.exit(1)

    # --------------------------------------------------------
    # Read PDF text.
    # --------------------------------------------------------

    lines = get_pdf_lines(
        pdf_path
    )

    # --------------------------------------------------------
    # Find events.
    # --------------------------------------------------------

    events = find_events(
        lines
    )

    if not events:

        print(
            "ERROR: No events found."
        )

        sys.exit(1)

    print()
    print("Events found:")

    for number, event in enumerate(
        events,
        start=1,
    ):

        print(
            f"  {number}. "
            f"{event['grade_level']} - "
            f"{event['event_name']}"
        )

    # --------------------------------------------------------
    # Extract judge names for each event.
    # --------------------------------------------------------

    all_judges = []

    for event_number, event in enumerate(
        events
    ):

        event_index = event[
            "line_index"
        ]

        if event_number + 1 < len(events):

            next_event_index = events[
                event_number + 1
            ]["line_index"]

        else:

            next_event_index = len(lines)

        names = extract_judge_names(
            lines,
            event_index,
            next_event_index,
        )

        description = (
            f"{event['grade_level']} - "
            f"{event['event_name']}"
        )

        print()
        print(
            f"Judges for {description}:"
        )

        print(
            f"  Piping Judge 1: "
            f"{names['piping_1'] or '[missing]'}"
        )

        print(
            f"  Piping Judge 2: "
            f"{names['piping_2'] or '[missing]'}"
        )

        print(
            f"  Drumming Judge: "
            f"{names['drumming'] or '[missing]'}"
        )

        print(
            f"  Ensemble Judge: "
            f"{names['ensemble'] or '[missing]'}"
        )

        names = prompt_for_missing_judges(
            names,
            description,
        )

        all_judges.append(names)

    # --------------------------------------------------------
    # Get tables from Tabula.
    # --------------------------------------------------------

    tables = extract_tables(
        pdf_path
    )

    if not tables:

        print(
            "ERROR: Tabula found no tables."
        )

        sys.exit(1)

    # --------------------------------------------------------
    # Process tables.
    # --------------------------------------------------------

    all_results = []

    for table_number, table in enumerate(
        tables,
        start=1,
    ):

        if table_number > len(events):

            print(
                f"WARNING: Table {table_number} "
                f"does not correspond to an event. "
                f"Skipping."
            )

            continue

        result = extract_event_table(
            table,

            events[
                table_number - 1
            ],

            all_judges[
                table_number - 1
            ],

            table_number,
        )

        if not result.empty:

            all_results.append(
                result
            )

    # --------------------------------------------------------
    # Make sure we got something.
    # --------------------------------------------------------

    if not all_results:

        print()
        print("=" * 70)

        print(
            "ERROR: No band results were extracted."
        )

        print("=" * 70)

        sys.exit(1)

    # --------------------------------------------------------
    # Combine everything into one CSV.
    # --------------------------------------------------------

    final_df = pd.concat(
        all_results,
        ignore_index=True,
    )

    columns = [
        "Event Name",
        "Grade Level",
        "Band",

        "Piping Judge 1 Name",
        "Piping Judge 1 Score",

        "Piping Judge 2 Name",
        "Piping Judge 2 Score",

        "Drumming Judge Name",
        "Drumming Judge Score",

        "Ensemble Judge Name",
        "Ensemble Judge Score",

        "Total Score",
        "Placing",
        "Aggregate Points",
    ]

    final_df = final_df[
        columns
    ]

    # --------------------------------------------------------
    # Write CSV.
    # --------------------------------------------------------

    final_df.to_csv(
        OUTPUT_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    print()
    print("=" * 70)

    print("Extraction complete.")

    print(
        f"Events:  {len(events)}"
    )

    print(
        f"Rows:    {len(final_df)}"
    )

    print(
        f"Columns: {len(final_df.columns)}"
    )

    print(
        f"Output:  {OUTPUT_CSV}"
    )

    print("=" * 70)


# ============================================================
# Entry point
# ============================================================

if __name__ == "__main__":
    main()