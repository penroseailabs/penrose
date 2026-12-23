package app.penrose.kit;

import java.util.ArrayList;
import java.util.List;

/** Rows for the agent: a line of column names, then a line a row, " | " between the cells. A column with nothing in
 *  any row is left out; a cell with nothing is "-". */
public final class Table {
    private final String[] columns;
    private final List<String[]> rows = new ArrayList<>();

    public Table(String... columns) { this.columns = columns; }

    public Table row(Object... cells) {
        String[] row = new String[columns.length];
        for (int i = 0; i < row.length; i++) {
            Object cell = i < cells.length ? cells[i] : null;
            // One line a row, and no cell that looks like two.
            row[i] = cell == null ? "" : cell.toString().replaceAll("\\s+", " ").replace('|', '/').trim();
        }
        rows.add(row);
        return this;
    }

    public int size() { return rows.size(); }

    @Override
    public String toString() {
        List<Integer> kept = new ArrayList<>();
        for (int i = 0; i < columns.length; i++) {
            for (String[] row : rows) if (!row[i].isEmpty()) { kept.add(i); break; }
        }
        StringBuilder b = new StringBuilder();
        line(b, columns, kept);
        for (String[] row : rows) line(b.append('\n'), row, kept);
        return b.toString();
    }

    private static void line(StringBuilder b, String[] cells, List<Integer> kept) {
        for (int i = 0; i < kept.size(); i++) {
            String cell = cells[kept.get(i)];
            b.append(i == 0 ? "" : " | ").append(cell.isEmpty() ? "-" : cell);
        }
    }
}
