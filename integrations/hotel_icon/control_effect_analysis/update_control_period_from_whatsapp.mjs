import path from "node:path";
import { pathToFileURL } from "node:url";
import { createRequire } from "node:module";
import { stat } from "node:fs/promises";

async function loadArtifactTool() {
  const explicit = process.env.HOTELICON_ARTIFACT_TOOL_MODULE_PATH;
  if (!explicit) return import("@oai/artifact-tool");
  const resolved = path.resolve(explicit);
  if ((await stat(resolved)).isDirectory()) {
    const entry = createRequire(path.join(resolved, "hotelicon-resolver.cjs")).resolve("@oai/artifact-tool");
    return import(pathToFileURL(entry).href);
  }
  return import(pathToFileURL(resolved).href);
}

const { FileBlob, SpreadsheetFile } = await loadArtifactTool();

const EXPECTED_HEADERS = [
  "date",
  "start_time_hkt",
  "end_time_hkt",
  "crosses_midnight",
  "window_label",
  "chwst_before_c",
  "chwst_after_c",
  "control_action",
  "source_message",
  "last_updated_hkt",
  "updated_by",
  "notes",
];

function fail(message) {
  throw new Error(message);
}

function parseArguments(argv) {
  if (argv[0] === "--probe" && argv[1] === "--input" && argv[2] && argv.length === 3) {
    return { probe: true, input: argv[2] };
  }
  const result = {};
  for (let index = 0; index < argv.length; index += 2) {
    const flag = argv[index];
    const value = argv[index + 1];
    if (!["--input", "--output", "--payload-json"].includes(flag) || value === undefined) {
      fail("Usage: --input <xlsx> --output <xlsx> --payload-json <json>");
    }
    result[flag.slice(2)] = value;
  }
  if (!result.input || !result.output || !result["payload-json"]) {
    fail("Usage: --input <xlsx> --output <xlsx> --payload-json <json>");
  }
  return result;
}

function parsePayload(raw) {
  let payload;
  try {
    payload = JSON.parse(raw);
  } catch {
    fail("Invalid --payload-json JSON.");
  }
  const previous = Number(payload.previous_value);
  const recommended = Number(payload.recommended);
  if (!Number.isFinite(previous) || !Number.isFinite(recommended)) {
    fail("Payload requires numeric previous_value and recommended.");
  }
  const received = parseHktMinute(String(payload.received_at ?? ""));
  return { previous, recommended, source: payload.source, receivedDate: received.date, receivedTime: received.time, receivedAt: received.text, receivedKey: received.key };
}

function parseHktMinute(value) {
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})$/);
  if (!match) fail("received_at must be a valid HKT local minute in YYYY-MM-DD HH:MM format.");
  const [, yearText, monthText, dayText, hourText, minuteText] = match;
  const [year, month, day, hour, minute] = [yearText, monthText, dayText, hourText, minuteText].map(Number);
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > daysInMonth || hour > 23 || minute > 59) {
    fail("received_at must be a valid HKT local minute in YYYY-MM-DD HH:MM format.");
  }
  return {
    date: `${yearText}-${monthText}-${dayText}`,
    time: `${hourText}:${minuteText}`,
    text: value,
    key: Number(`${yearText}${monthText}${dayText}${hourText}${minuteText}`),
  };
}

function plainDate(value) {
  if (value instanceof Date) return value.toISOString().slice(0, 10);
  if (typeof value === "number" && Number.isFinite(value)) {
    const excelEpoch = Date.UTC(1899, 11, 30);
    return new Date(excelEpoch + Math.trunc(value) * 86400000).toISOString().slice(0, 10);
  }
  return String(value ?? "").slice(0, 10);
}

function closedLabel(value) {
  return String(value ?? "")
    .replace(/\s*\(\s*ongoing\s*\)/gi, "")
    .replace(/\bongoing\b/gi, "")
    .replace(/\s+/g, " ")
    .trim();
}

async function computedRowStyles(workbook, sheet, rowAddress) {
  const inspection = await workbook.inspect({
    kind: "computedStyle",
    sheetId: sheet.name,
    range: rowAddress,
    maxChars: 20000,
  });
  return inspection.ndjson.split("\n").filter(Boolean).map((line) => JSON.parse(line).style);
}

function replayComputedStyle(range, style) {
  const format = {
    wrapText: Boolean(style.wrapText),
    horizontalAlignment: style.horizontalAlignment ?? "general",
  };
  if (style.verticalAlignment) format.verticalAlignment = style.verticalAlignment;
  if (style.fill?.color?.value) format.fill = `#${style.fill.color.value}`;
  if (style.numberFormat) format.numberFormat = style.numberFormat;
  if (style.border && Object.keys(style.border).length) {
    format.borders = Object.fromEntries(
      Object.entries(style.border).map(([edge, border]) => [edge, {
        style: border.style,
        ...(border.color?.value ? { color: `#${border.color.value}` } : {}),
      }]),
    );
  }
  if (style.font) {
    format.font = {};
    if (style.font.fontSize) format.font.size = style.font.fontSize;
    if (style.font.typeface) format.font.name = style.font.typeface;
    if (style.font.bold !== undefined) format.font.bold = style.font.bold;
    if (style.font.italic !== undefined) format.font.italic = style.font.italic;
    if (style.font.fill?.color?.value) format.font.color = `#${style.font.fill.color.value}`;
  }
  range.format = format;
}

function rowHasContent(row) {
  return row.some((value) => String(value ?? "").trim() !== "");
}

function validateLogRow(row, excelRow) {
  const validDate = /^\d{4}-\d{2}-\d{2}$/.test(plainDate(row[0]));
  const validStart = /^\d{2}:\d{2}$/.test(String(row[1] ?? ""));
  const end = String(row[2] ?? "");
  const validEnd = end === "" || /^\d{2}:\d{2}$/.test(end);
  const validNumbers = Number.isFinite(Number(row[5])) && Number.isFinite(Number(row[6]));
  if (!validDate || !validStart || !validEnd || !validNumbers || !String(row[4] ?? "").trim()) {
    fail(`Ambiguous or non-log content in A:L at row ${excelRow}; refusing fallback.`);
  }
}

function locateLog(sheet) {
  const nativeTable = sheet.tables.items[0];
  if (nativeTable) {
    const range = nativeTable.getRange();
    return { mode: "table", table: nativeTable, range, values: range.values };
  }
  const used = sheet.getUsedRange(true);
  if (!used) fail("Workbook first sheet is empty.");
  const scan = sheet.getRangeByIndexes(0, 0, used.rowCount, EXPECTED_HEADERS.length).values;
  let lastContiguous = 0;
  let gapSeen = false;
  for (let index = 1; index < scan.length; index += 1) {
    if (!rowHasContent(scan[index])) {
      gapSeen = true;
      continue;
    }
    if (gapSeen) fail(`Ambiguous content below a gap in A:L at row ${index + 1}; refusing fallback.`);
    validateLogRow(scan[index], index + 1);
    lastContiguous = index;
  }
  if (lastContiguous < 1) fail("No contiguous control-period log rows found in A:L.");
  const range = sheet.getRange(`A1:L${lastContiguous + 1}`);
  return { mode: "region", table: null, range, values: range.values };
}

function validateHeaders(values) {
  const headers = (values[0] ?? []).map((value) => String(value ?? ""));
  if (headers.length !== EXPECTED_HEADERS.length || JSON.stringify(headers) !== JSON.stringify(EXPECTED_HEADERS)) {
    fail(`Header mismatch: expected exactly ${EXPECTED_HEADERS.join(",")}.`);
  }
}

function locateOngoing(rows) {
  const blankEndRows = rows
    .map((row, index) => ({ row, index }))
    .filter(({ row }) => String(row[0] ?? "").trim() !== "" && String(row[2] ?? "").trim() === "");
  const ongoing = blankEndRows.filter(({ row }) => /\bongoing\b/i.test(`${String(row[4] ?? "")} ${String(row[11] ?? "")}`));
  if (blankEndRows.length !== ongoing.length) {
    fail("Found a row with blank end_time_hkt but no semantic ongoing marker in window_label or notes.");
  }
  if (ongoing.length !== 1) {
    fail(`Expected exactly one ongoing row with blank end_time_hkt; found ${ongoing.length}.`);
  }
  return ongoing[0];
}

async function main() {
  const args = parseArguments(process.argv.slice(2));
  if (args.probe) {
    const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(args.input));
    const sheet = workbook.worksheets.getItemAt(0);
    const log = locateLog(sheet);
    validateHeaders(log.values);
    locateOngoing(log.values.slice(1));
    console.log(JSON.stringify({ status: "probe", mode: log.mode, rowCount: log.values.length - 1 }));
    process.exit(0);
  }
  if (path.resolve(args.input) === path.resolve(args.output)) {
    fail("Input and output must resolve to different paths.");
  }
  const payload = parsePayload(args["payload-json"]);
  const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(args.input));
  const sheet = workbook.worksheets.getItemAt(0);
  const log = locateLog(sheet);
  let table = log.table;
  const tableRange = log.range;
  const values = log.values;
  validateHeaders(values);

  const rows = values.slice(1);
  const ongoing = locateOngoing(rows);
  const ongoingRow = ongoing.row;
  const ongoingStart = parseHktMinute(`${plainDate(ongoingRow[0])} ${String(ongoingRow[1] ?? "")}`);
  if (payload.receivedKey < ongoingStart.key) {
    fail(`received_at ${payload.receivedAt} is before ongoing start ${ongoingStart.text}.`);
  }

  let transitionAdded = false;
  if (payload.previous !== payload.recommended) {
    transitionAdded = true;
    const { row, index } = ongoing;
    const closed = [...row];
    closed[2] = payload.receivedTime;
    closed[3] = payload.receivedDate > plainDate(closed[0]);
    closed[4] = closedLabel(closed[4]);
    closed[11] = `Ended ${payload.receivedAt} HKT.`;
    const sourceRowRange = tableRange.getRow(index + 1);
    sourceRowRange.values = [closed];
    const priorStyles = await computedRowStyles(workbook, sheet, sourceRowRange.address);

    const recommendedText = String(payload.recommended);
    const newRow = [
      payload.receivedDate,
      payload.receivedTime,
      "",
      false,
      `CHWST ${recommendedText}C (ongoing)`,
      payload.previous,
      payload.recommended,
      `CHWST setpoint changed to ${recommendedText}C`,
      payload.source || "WhatsApp field setpoint report.",
      payload.receivedAt,
      "WhatsApp bot",
      "HKT. Current ongoing field setpoint period.",
    ];
    let appendedRange;
    if (table) {
      table.rows.add(null, [newRow]);
      const expandedTableRange = table.getRange();
      appendedRange = expandedTableRange.getRow(expandedTableRange.rowCount - 1);
      appendedRange.values = [newRow];
    } else {
      appendedRange = sheet.getRange(`A${values.length + 1}:L${values.length + 1}`);
      appendedRange.values = [newRow];
    }
    priorStyles.forEach((style, columnIndex) => {
      replayComputedStyle(appendedRange.getCell(0, columnIndex), style);
    });
    appendedRange.getCell(0, 3).format.numberFormat = "General";
  }

  const output = await SpreadsheetFile.exportXlsx(workbook);
  await output.save(args.output);
  console.log(JSON.stringify({ status: "staged", transitionAdded }));
  process.exit(0);
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exit(1);
});
