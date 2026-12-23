package app.penrose.kit;

import java.util.ArrayList;
import java.util.List;

/** Rows for the agent: a line of column names, then a line a row, " | " between the cells. A column with nothing in
 *  any row is left out, one that says the same in every row is said once, above; a cell with nothing is "-". */
public final class Table {
    private static final int SAME_IN = 4;  // rows, from which saying it once is shorter and still easy to follow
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
        StringBuilder same = new StringBuilder();
        for (int i = 0; i < columns.length; i++) {
            boolean any = false, all = rows.size() >= SAME_IN;
            for (String[] row : rows) {
                any |= !row[i].isEmpty();
                all &= row[i].equals(rows.get(0)[i]);
            }
            if (any && all) same.append(same.length() == 0 ? "in every row: " : ", ").append(columns[i]).append(" = ").append(rows.get(0)[i]);
            else if (any) kept.add(i);
        }
        StringBuilder b = new StringBuilder(same).append(same.length() == 0 || kept.isEmpty() ? "" : "\n");
        if (kept.isEmpty()) return b.toString();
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
