import re
import sys
from pathlib import Path

import pandas as pd
import tabula
from pypdf import PdfReader


# ============================================================
# Configuration
# ============================================================

INPUT_PDF_DIRECTORY = "input_pdfs"
OUTPUT_CSV = "pipe_band_competition_results.csv"
MISSING_VALUE = "n/a"


# ============================================================
# Basic utilities
# ============================================================

def clean_text(value):
    """Normalize whitespace in text extracted from the PDF."""

    if value is None or pd.isna(value):
        return ""

    return re.sub(r"\s+", " ", str(value)).strip()


def is_integer(value):
    """Return True if value is an integer, including Tabula's ``3.0``."""

    value = clean_text(value)

    return bool(re.fullmatch(r"\d+(?:\.0+)?", value))


def normalize_integer(value):
    """Return an integer-like value without Tabula's trailing ``.0``."""

    value = clean_text(value)
    match = re.fullmatch(r"(\d+)(?:\.0+)?", value)

    return match.group(1) if match else value


def integer_tokens(value):
    """Return integer-like tokens from one potentially merged Tabula cell."""

    value = clean_text(value)
    if not re.fullmatch(r"\d+(?:\.0+)?(?:\s+\d+(?:\.0+)?)*", value):
        return []

    return [normalize_integer(token) for token in value.split()]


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
    r"^Grade\s+(\d+)\s+(.+?)(?:\s+(\d{1,2}/\d{1,2}/\d{4}))?$",
    re.IGNORECASE,
)
JUVENILE_EVENT_PATTERN = re.compile(
    r"^Juvenile\s+Grade\s+(\d+)\s+(.+?)(?:\s+(\d{1,2}/\d{1,2}/\d{4}))?$",
    re.IGNORECASE,
)
DATE_PATTERN = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")


def find_events(lines):
    """
    Find event headings in the PDF.

    Returns a list containing the event name, grade, and
    location of the event heading in the text.
    """

    events = []

    for index, line in enumerate(lines):

        match = EVENT_PATTERN.match(line)

        if match:
            events.append({
                "line_index": index,
                "grade_level": f"Grade {match.group(1)}",
                "event_name": match.group(2).strip(),
                "date": match.group(3) or "",
            })
            continue

        match = JUVENILE_EVENT_PATTERN.match(line)
        if not match:
            continue

        event_name = match.group(2).strip()
        event_date = match.group(3) or ""

        # Some PDFs wrap a Juvenile event name and its date over following
        # lines, e.g. "March, Slow March," / "March" / "7/12/2025".
        if not event_date:
            for next_line in lines[index + 1:index + 4]:
                if DATE_PATTERN.fullmatch(next_line):
                    event_date = next_line
                    break
                event_name = f"{event_name} {next_line}"

        events.append({
            "line_index": index,
            "grade_level": f"Juvenile Grade {match.group(1)}",
            "event_name": event_name.strip(),
            "date": event_date,
        })

    return events


def get_competition_details(lines):
    """Return the competition name and location from text before first event."""

    first_event_index = next(
        (
            index for index, line in enumerate(lines)
            if EVENT_PATTERN.match(line)
        ),
        None,
    )
    header_lines = (
        lines[:first_event_index]
        if first_event_index is not None else lines
    )
    header_text = " ".join(header_lines).strip()

    # Result PDFs often merge the title and location into one string, e.g.
    # "Payson Scottish FestivalPayson, Utah".  A lower-case/digit-to-upper-
    # case transition immediately before the city separates the two.
    location_pattern = re.compile(
        r"[A-Z][A-Za-z .'-]*,\s*[A-Z][A-Za-z .'-]*$"
    )
    split_points = list(
        re.finditer(r"(?<=[a-z0-9])(?=[A-Z])", header_text)
    )

    for split_point in reversed(split_points):
        location = header_text[split_point.start():].strip()
        if location_pattern.fullmatch(location):
            return header_text[:split_point.start()].strip(), location

    # Some PDFs put the title and location on separate text lines.
    if len(header_lines) > 1:
        location = header_lines[-1]
        if location_pattern.fullmatch(location):
            return " ".join(header_lines[:-1]).strip(), location

    return header_text, ""


# ============================================================
# Missing judge-name prompts
# ============================================================

def prompt_for_missing_judges(
    names,
    event_description,
    pdf_name,
    previous_judge_names=None,
):
    """
    Prompt individually for missing judge names.  A judge from the preceding
    table in the same PDF may be reused by pressing Enter.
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
            f"{label} for {event_description} "
            f"in {pdf_name}."
        )

        previous_name = None
        if previous_judge_names:
            previous_name = previous_judge_names.get(key)

        while True:

            if previous_name:
                value = input(
                    f"Enter {label} name "
                    f"(Enter to reuse '{previous_name}'): "
                ).strip()
            else:
                value = input(
                    f"Enter {label} name: "
                ).strip()

            if value:
                names[key] = value
                break

            if previous_name:
                names[key] = previous_name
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

    # Tabula occasionally inserts a completely blank separator column.  It
    # must not count as a score column or it prevents result-row parsing.
    table = table.loc[:, table.apply(
        lambda column: any(value != "" for value in column),
        axis=0,
    )]

    return table.reset_index(drop=True)


# ============================================================
# Judge-name extraction from Tabula headers
# ============================================================

def extract_judge_names_from_table(table):
    """Extract judge names from the labeled columns of a Tabula table."""

    table = clean_table(table)
    names = {
        "piping_1": None,
        "piping_2": None,
        "drumming": None,
        "ensemble": None,
    }
    judge_header_patterns = {
        "piping_1": r"piping.*judge 1",
        "piping_2": r"piping.*judge 2",
        "drumming": r"drumming.*judge",
        "ensemble": r"ensemble.*judge",
    }
    header_end = find_judge_header_end(table)
    if header_end is None:
        return names

    header_rows = table.iloc[:header_end]
    non_name_values = {
        "piping", "judge 1", "judge 2", "drumming", "judge",
        "ensemble", "total", "score", "placing", "aggregate", "points",
    }

    for key, header_pattern in judge_header_patterns.items():
        for column in table.columns:
            header_text = " ".join(
                clean_text(value).lower()
                for value in header_rows[column]
            )

            if not re.search(header_pattern, header_text):
                continue

            name_parts = []
            for value in header_rows[column]:
                value = clean_text(value)
                if not value or value.lower() in non_name_values:
                    continue

                # A narrow Tabula column can merge its label and its name,
                # e.g. "Piping Piping Judge 1 Judge 2 Bob Mason Bob Mason".
                value = re.sub(
                    r"\b(?:piping|drumming|ensemble|judge|total|score|"
                    r"placing|aggregate|points|1|2)\b",
                    "",
                    value,
                    flags=re.IGNORECASE,
                )
                value = clean_text(value)
                if value:
                    name_parts.append(value)

            if name_parts:
                name = " ".join(name_parts)
                words = name.split()
                midpoint = len(words) // 2
                if len(words) % 2 == 0 and words[:midpoint] == words[midpoint:]:
                    name = " ".join(words[:midpoint])
                names[key] = name
            break

    return names


def find_judge_header_end(table):
    """Return the first body-row index after a complete judge header.

    This does not rely on a parseable result row: some valid event tables
    contain only critiques or placings and therefore have no score row.
    """

    required_patterns = {
        r"piping.*judge 1",
        r"piping.*judge 2",
        r"drumming.*judge",
        r"ensemble.*judge",
    }

    found_patterns = {
        pattern
        for pattern in required_patterns
        if any(
            re.search(
                pattern,
                " ".join(
                    clean_text(value).lower()
                    for value in table[column]
                ),
            )
            for column in table.columns
        )
    }
    if found_patterns != required_patterns:
        return None

    # Tabula keeps the band name in the first column; its first nonblank cell
    # begins the body, even if that row has no numeric scores.
    first_column = table.columns[0]
    for index, value in enumerate(table[first_column]):
        if clean_text(value):
            return index

    return None


def table_has_judge_headers(table):
    """Return True when a table starts a new event rather than continuing one."""

    table = clean_table(table)

    return find_judge_header_end(table) is not None


def group_tables_by_event(tables, event_count):
    """Group page-split continuation tables with their preceding event."""

    groups = []
    unassigned_tables = []

    for table_number, table in enumerate(tables, start=1):
        if table_has_judge_headers(table):
            if len(groups) >= event_count:
                unassigned_tables.append(
                    (table_number, "No matching event heading")
                )
            else:
                groups.append([(table_number, table)])
        elif groups:
            # A headerless table on the following page is a continuation of
            # the preceding event table.
            groups[-1].append((table_number, table))
        else:
            unassigned_tables.append(
                (table_number, "Continuation table appears before any event")
            )

    while len(groups) < event_count:
        groups.append([])

    return groups, unassigned_tables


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
    # Everything before the first numeric value is the band.  A valid row may
    # contain a placing but no scores, so fall back to everything before the
    # placing when no numeric score was extracted.
    # --------------------------------------------------------

    first_numeric_index = None

    for index, value in enumerate(values):

        if integer_tokens(value):

            first_numeric_index = index
            break

    band = " ".join(
        values[:first_numeric_index]
        if first_numeric_index is not None
        else values[:placing_index]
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
        token
        for value in values[:placing_index]
        for token in integer_tokens(value)
    ]

    if len(score_values) > 5:
        return None

    score_values.extend(
        [MISSING_VALUE] * (5 - len(score_values))
    )

    # --------------------------------------------------------
    # The value after placing is aggregate points.
    # --------------------------------------------------------

    aggregate_points = MISSING_VALUE

    if placing_index + 1 < len(values):

        if is_integer(
            values[placing_index + 1]
        ):
            aggregate_points = (
                normalize_integer(values[placing_index + 1])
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
            "Competition Name":
                event["competition_name"],

            "Location":
                event["location"],

            "Date":
                event["date"],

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

def process_pdf(pdf_path, failed_tables):
    """Extract all result rows from one PDF.

    Exceptions are intentionally allowed to reach the batch runner, where a
    failure can be recorded without stopping the remaining PDFs.
    """

    print()
    print("=" * 70)
    print(f"Processing: {pdf_path.name}")

    lines = get_pdf_lines(pdf_path)
    events = find_events(lines)

    if not events:
        raise ValueError("No event headings were found")

    competition_name, location = get_competition_details(lines)
    for event in events:
        event["competition_name"] = competition_name
        event["location"] = location

    print(f"Competition: {competition_name or '[missing]'}")
    print(f"Location: {location or '[missing]'}")

    print("Events found:")
    for number, event in enumerate(events, start=1):
        print(
            f"  {number}. {event['grade_level']} - "
            f"{event['event_name']} {event['date']}"
        )

    tables = extract_tables(pdf_path)
    if not tables:
        raise ValueError("Tabula found no tables")

    table_groups, unassigned_tables = group_tables_by_event(
        tables,
        len(events),
    )
    for table_number, reason in unassigned_tables:
        failed_tables.append((pdf_path.name, table_number, reason))

    all_judges = []
    previous_judge_names = None
    for event_number, event in enumerate(events):
        event_tables = table_groups[event_number]
        if event_tables:
            _, first_table = event_tables[0]
            names = extract_judge_names_from_table(first_table)
        else:
            names = {
                "piping_1": None,
                "piping_2": None,
                "drumming": None,
                "ensemble": None,
            }
        description = f"{event['grade_level']} - {event['event_name']}"

        print(f"\nJudges for {description}:")
        print(f"  Piping Judge 1: {names['piping_1'] or '[missing]'}")
        print(f"  Piping Judge 2: {names['piping_2'] or '[missing]'}")
        print(f"  Drumming Judge: {names['drumming'] or '[missing]'}")
        print(f"  Ensemble Judge: {names['ensemble'] or '[missing]'}")
        names = prompt_for_missing_judges(
            names,
            description,
            pdf_path.name,
            previous_judge_names,
        )
        all_judges.append(names)
        previous_judge_names = names

    results = []
    for event_number, event_tables in enumerate(table_groups):
        if not event_tables:
            failed_tables.append(
                (pdf_path.name, "[missing]", "No table found for event")
            )
            continue

        for table_number, table in event_tables:
            result = extract_event_table(
                table,
                events[event_number],
                all_judges[event_number],
                table_number,
            )
            if result.empty:
                failed_tables.append(
                    (pdf_path.name, table_number, "No band result rows found")
                )
            else:
                results.append(result)

    if not results:
        raise ValueError("No band result rows were extracted")

    return results


def main():

    columns = [
        "Competition Name",
        "Location",
        "Date",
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

    input_directory = Path(INPUT_PDF_DIRECTORY)
    input_directory.mkdir(exist_ok=True)

    pdf_paths = sorted(
        path for path in input_directory.iterdir()
        if path.is_file() and path.suffix.lower() == ".pdf"
    )

    if not pdf_paths:
        print(f"No PDFs found in: {input_directory}")
        print("Add PDF files to this folder and run the script again.")
        return

    all_results = []
    failed_pdfs = []
    failed_tables = []

    for pdf_path in pdf_paths:
        try:
            all_results.extend(process_pdf(pdf_path, failed_tables))
        except Exception as error:
            reason = f"{type(error).__name__}: {error}"
            failed_pdfs.append((pdf_path.name, reason))
            print(f"WARNING: Skipping {pdf_path.name} ({reason})")

    new_results = (
        pd.concat(all_results, ignore_index=True)[columns]
        if all_results else pd.DataFrame(columns=columns)
    )

    # Preserve earlier results, then remove exact duplicate entries.  The
    # complete output row is the identity: rerunning a PDF, or placing the
    # same event in multiple PDFs, will not create a second CSV entry.
    output_path = Path(OUTPUT_CSV)
    if output_path.exists():
        existing_results = pd.read_csv(
            output_path,
            dtype=str,
            keep_default_na=False,
            encoding="utf-8-sig",
        )
        missing_columns = set(columns) - set(existing_results.columns)
        for column in missing_columns:
            existing_results[column] = ""
        existing_results = existing_results[columns]
    else:
        existing_results = pd.DataFrame(columns=columns)

    # When adding the metadata columns to an existing CSV, enrich a matching
    # old row before deduplication.  This prevents a rerun from adding the
    # same result a second time merely because the old row had blank metadata.
    metadata_columns = ["Competition Name", "Location", "Date"]
    result_identity_columns = [
        column for column in columns
        if column not in metadata_columns
    ]
    metadata_by_result = {
        tuple(row[column] for column in result_identity_columns): {
            column: row[column] for column in metadata_columns
        }
        for _, row in new_results.iterrows()
    }
    for index, row in existing_results.iterrows():
        metadata = metadata_by_result.get(
            tuple(row[column] for column in result_identity_columns)
        )
        if not metadata:
            continue
        for column, value in metadata.items():
            if not row[column] and value:
                existing_results.at[index, column] = value

    combined_results = pd.concat(
        [existing_results, new_results], ignore_index=True
    )
    final_df = combined_results.drop_duplicates(
        subset=columns,
        keep="first",
    ).reset_index(drop=True)
    added_rows = len(final_df) - len(existing_results)
    skipped_duplicates = len(combined_results) - len(final_df)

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
        f"PDFs:    {len(pdf_paths)}"
    )

    print(
        f"Rows:    {len(final_df)} ({added_rows} new)"
    )

    print(f"Duplicates skipped: {skipped_duplicates}")

    if failed_pdfs:
        print("\nFailed PDFs:")
        for pdf_name, reason in failed_pdfs:
            print(f"  - {pdf_name}: {reason}")

    if failed_tables:
        print("\nFailed tables:")
        for pdf_name, table_number, reason in failed_tables:
            print(f"  - {pdf_name}, table {table_number}: {reason}")
    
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
