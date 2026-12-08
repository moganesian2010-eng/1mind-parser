import { createRequire } from "node:module";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

// Point the builder at the bundled dependencies; running the parser needs only Python.
const bundledModules = process.env.ONE_MIND_ARTIFACT_MODULES;
const require = bundledModules ? createRequire(join(bundledModules, "resolver.cjs")) : createRequire(import.meta.url);
const { SpreadsheetFile, Workbook } = require("@oai/artifact-tool");

const columns = [
  ["Название", 28], ["Город", 15], ["Адрес", 38], ["Ниша", 19],
  ["Сотовый", 23], ["Telegram", 32], ["WhatsApp", 29], ["Сайт", 28],
  ["Яндекс Карты", 30],
];
const workbook = Workbook.create();
const sheet = workbook.worksheets.add("Заведения");
sheet.showGridLines = false;
sheet.freezePanes.freezeRows(1);
sheet.getRange("A1:I1").values = [columns.map(([label]) => label)];
sheet.getRange("A1:I51").format.font = { name: "Helvetica Neue", size: 10, color: "#172534" };
sheet.getRange("A1:I51").format.verticalAlignment = "center";
sheet.getRange("A2:I51").format.rowHeight = 14;
sheet.getRange("E2:E51").setNumberFormat("@");
sheet.getRange("A2:D51").format.wrapText = true;
sheet.getRange("E2:G51").format.wrapText = true;
for (let index = 2; index <= 51; index += 2) {
  sheet.getRange(`A${index}:I${index}`).format.fill = "#F2F7F5";
}
const header = sheet.getRange("A1:I1");
header.format.fill = "#172534";
header.format.font = { name: "Helvetica Neue", size: 10, color: "#FFFFFF", bold: true };
header.format.rowHeight = 24;
for (const [index, [, width]] of columns.entries()) {
  sheet.getRangeByIndexes(0, index, 51, 1).format.columnWidth = width;
}
const license = workbook.worksheets.add("Лицензия");
license.showGridLines = false;
license.getRange("A1:A2").values = [
  ["© OpenStreetMap contributors · ODbL"],
  ["https://www.openstreetmap.org/copyright"],
];
license.getRange("A1:A2").format.columnWidth = 54;
license.getRange("A1:A2").format.font = { name: "Helvetica Neue", size: 10, color: "#172534" };
license.getRange("A1").format.font.bold = true;

const template = await SpreadsheetFile.exportXlsx(workbook);
await template.save(fileURLToPath(new URL("locations-template.xlsx", import.meta.url)));
