# Download MIBGAS gas price data (annual files) and plot from selected date range
from io import StringIO
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from datetime import datetime
import urllib.error
import urllib.request
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk


def build_mibgas_url(year):
    return (
        f"https://www.mibgas.es/en/file-access/MIBGAS_Data_{year}.csv"
        f"?path=AGNO_{year}/XLS"
    )


def fetch_mibgas_year(year, timeout=20):
    """
    Downloads and parses a single year's MIBGAS CSV file.
    Skips the 'Fecha Emisión' metadata header line and normalizes columns.
    """
    url = build_mibgas_url(year)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw_bytes = response.read()

        text = None
        for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue

        if text is None:
            raise ValueError("Unable to decode MIBGAS CSV file.")

        lines = text.splitlines()
        if not lines:
            raise ValueError("Empty MIBGAS response.")

        # Drop leading 'Fecha Emisión :...' line if present
        if lines[0].strip().lower().startswith("fecha emisión") or lines[0].strip().lower().startswith("fecha emision"):
            csv_body = "\n".join(lines[1:])
        else:
            csv_body = "\n".join(lines)

        # Auto-detect delimiter (semicolon or comma)
        header_line = csv_body.splitlines()[0] if csv_body.splitlines() else ""
        sep = ";" if header_line.count(";") >= header_line.count(",") else ","

        df = pd.read_csv(StringIO(csv_body), sep=sep)
        df.columns = [str(c).strip() for c in df.columns]

        required = {"Trading day", "Product", "Place of delivery", "MIBGAS Daily Price [EUR/MWh]"}
        missing = required - set(df.columns)
        if missing:
            raise ValueError(f"Missing expected columns: {', '.join(sorted(missing))}")

        # Clean string fields
        for col in ("Product", "Place of delivery", "Area"):
            if col in df.columns:
                df[col] = df[col].astype(str).str.strip()

        # Parse DD/MM/YYYY trading day
        df["trading_date"] = pd.to_datetime(
            df["Trading day"].astype(str).str.strip(),
            format="%d/%m/%Y",
            errors="coerce",
        ).dt.date

        # Handle decimal commas or dots in price
        raw_price = df["MIBGAS Daily Price [EUR/MWh]"]
        if raw_price.dtype == object:
            raw_price = raw_price.astype(str).str.replace(",", ".", regex=False).str.strip()
        df["price (€/MWh)"] = pd.to_numeric(raw_price, errors="coerce")

        df = df.dropna(subset=["trading_date", "price (€/MWh)"])
        return df, f"Downloaded MIBGAS data for year {year} ({len(df)} rows).\n", None

    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code} when downloading MIBGAS year {year}.\n", f"HTTP {e.code} for {year}"
    except TimeoutError:
        return None, f"Timeout ({timeout}s) when downloading MIBGAS year {year}.\n", f"Timeout for {year}"
    except Exception as e:
        return None, f"Error loading MIBGAS year {year}: {e}\n", f"{year}: {e}"


def filter_mibgas_data(raw_df, start_date, end_date, place, area, product):
    """
    Filters combined MIBGAS rows by date range, place of delivery, optional area, and product.
    Returns a datetime-indexed DataFrame ready for plotting and CSV export.
    """
    mask = (raw_df["trading_date"] >= start_date) & (raw_df["trading_date"] <= end_date)

    if place and place != "ALL":
        mask &= raw_df["Place of delivery"].str.upper() == place.upper()

    if area and area != "ALL" and "Area" in raw_df.columns:
        mask &= raw_df["Area"].str.upper() == area.upper()

    if product and product != "ALL":
        mask &= raw_df["Product"].str.upper() == product.upper()

    filtered = raw_df.loc[mask].copy()
    if filtered.empty:
        return pd.DataFrame(columns=["Product", "Place of delivery", "price (€/MWh)"])

    filtered["datetime"] = pd.to_datetime(filtered["trading_date"])
    filtered = filtered.sort_values("datetime").set_index("datetime")

    keep_cols = [c for c in ["Product", "Place of delivery", "Area", "First Day Delivery", "Last Day Delivery", "price (€/MWh)"] if c in filtered.columns]
    return filtered[keep_cols]


def create_gui():
    root = tk.Tk()
    root.title("MIBGAS Price Plotter")
    root.geometry("1060x820")

    plotted_data = None
    year_cache = {}  # {year: DataFrame}
    is_fetching = False

    def append_log(message):
        text_area.insert(tk.END, message)
        text_area.see(tk.END)

    def finish_fetch_ui(filtered_df, missing_years, label_desc, fatal_error=None):
        nonlocal plotted_data, is_fetching
        is_fetching = False
        plot_button.config(state=tk.NORMAL)
        export_button.config(state=tk.NORMAL)

        if fatal_error:
            append_log(f"\nFatal error: {fatal_error}\n")
            canvas.draw()
            return

        if filtered_df is None or filtered_df.empty:
            plotted_data = None
            append_log("\nNo matching MIBGAS data found for the selected filters.\n")
            if missing_years:
                append_log(f"Unavailable/failed years: {', '.join(map(str, missing_years))}\n")
            canvas.draw()
            return

        plotted_data = filtered_df

        # If multiple products are selected (e.g. ALL), plot each product as its own line
        if filtered_df["Product"].nunique() > 1:
            for prod, grp in filtered_df.groupby("Product"):
                ax.plot(grp.index, grp["price (€/MWh)"], marker="o", markersize=3, label=prod)
        else:
            ax.plot(filtered_df.index, filtered_df["price (€/MWh)"], marker="o", markersize=4, label=label_desc)

        ax.set_xlabel("Trading Day")
        ax.set_ylabel("MIBGAS Daily Price [EUR/MWh]")
        ax.grid(True)
        ax.legend()
        ax.xaxis.set_major_locator(mdates.AutoDateLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d"))
        plt.setp(ax.get_xticklabels(), rotation=45, ha="right")

        fig.tight_layout()
        canvas.draw()

        max_price = filtered_df["price (€/MWh)"].max()
        min_price = filtered_df["price (€/MWh)"].min()
        avg_price = filtered_df["price (€/MWh)"].mean()

        append_log("\nSummary Statistics:\n")
        append_log(f"  Records:         {len(filtered_df)}\n")
        append_log(f"  Maximum Price:   {max_price:.2f} EUR/MWh\n")
        append_log(f"  Minimum Price:   {min_price:.2f} EUR/MWh\n")
        append_log(f"  Average Price:   {avg_price:.2f} EUR/MWh\n")
        if missing_years:
            append_log(f"  Failed Years:    {', '.join(map(str, missing_years))}\n")

    def fetch_worker(start_date, end_date, place, area, product):
        missing_years = []
        dfs_to_concat = []

        try:
            years = list(range(start_date.year, end_date.year + 1))
            for yr in years:
                if yr in year_cache:
                    root.after(0, append_log, f"Using cached MIBGAS data for year {yr}.\n")
                    dfs_to_concat.append(year_cache[yr])
                else:
                    df_yr, msg, err = fetch_mibgas_year(yr, timeout=20)
                    root.after(0, append_log, msg)
                    if err or df_yr is None:
                        missing_years.append(yr)
                    else:
                        year_cache[yr] = df_yr
                        dfs_to_concat.append(df_yr)

            if not dfs_to_concat:
                root.after(0, finish_fetch_ui, None, missing_years, "", None)
                return

            combined_raw = pd.concat(dfs_to_concat, ignore_index=True)
            filtered = filter_mibgas_data(combined_raw, start_date, end_date, place, area, product)
            desc = f"{product} | {place}" + (f" ({area})" if area != "ALL" else "")
            root.after(0, finish_fetch_ui, filtered, missing_years, desc, None)
        except Exception as exc:
            root.after(0, finish_fetch_ui, None, missing_years, "", str(exc))

    def plot_data_command():
        nonlocal is_fetching
        if is_fetching:
            return

        start_str = start_date_entry.get().strip()
        end_str = end_date_entry.get().strip()
        place = place_var.get().strip()
        area = area_var.get().strip()
        product = product_var.get().strip()

        try:
            start_date = datetime.strptime(start_str, "%Y%m%d").date()
            end_date = datetime.strptime(end_str, "%Y%m%d").date()
        except ValueError:
            messagebox.showerror("Invalid Date", "Please enter dates in YYYYMMDD format (e.g., 20261101).")
            return

        if start_date > end_date:
            messagebox.showerror("Invalid Date Range", "Start date cannot be after end date.")
            return

        ax.clear()
        text_area.delete("1.0", tk.END)
        canvas.draw()

        is_fetching = True
        plot_button.config(state=tk.DISABLED)
        export_button.config(state=tk.DISABLED)
        append_log(
            f"Querying MIBGAS ({product}, Place={place}, Area={area}) "
            f"from {start_date} to {end_date}...\n\n"
        )

        threading.Thread(
            target=fetch_worker,
            args=(start_date, end_date, place, area, product),
            daemon=True,
        ).start()

    def export_to_csv():
        if plotted_data is not None and not plotted_data.empty:
            file_path = filedialog.asksaveasfilename(
                defaultextension=".csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
            )
            if file_path:
                try:
                    export_df = plotted_data.copy()
                    export_df.index.name = "Trading day"
                    export_df.to_csv(file_path, encoding="utf-8-sig")
                    messagebox.showinfo("Export Successful", f"Data exported to {file_path}")
                except Exception as e:
                    messagebox.showerror("Export Error", f"An error occurred while exporting: {e}")
        else:
            messagebox.showwarning("No Data", "There is no data to export.")

    main_frame = ttk.Frame(root, padding="10")
    main_frame.pack(fill=tk.BOTH, expand=True)

    # Filter controls
    input_frame = ttk.Frame(main_frame)
    input_frame.pack(fill=tk.X, pady=5)

    ttk.Label(input_frame, text="Start (YYYYMMDD):").pack(side=tk.LEFT, padx=(0, 4))
    start_date_entry = ttk.Entry(input_frame, width=11)
    start_date_entry.insert(0, "20261101")
    start_date_entry.pack(side=tk.LEFT, padx=(0, 8))

    ttk.Label(input_frame, text="End (YYYYMMDD):").pack(side=tk.LEFT, padx=(0, 4))
    end_date_entry = ttk.Entry(input_frame, width=11)
    end_date_entry.insert(0, "20261119")
    end_date_entry.pack(side=tk.LEFT, padx=(0, 10))

    ttk.Label(input_frame, text="Product:").pack(side=tk.LEFT, padx=(0, 4))
    product_var = tk.StringVar(value="GDAES_D+1")
    product_combo = ttk.Combobox(
        input_frame,
        textvariable=product_var,
        values=["GDAES_D+1", "GMAES", "GQES_Q+1", "GYES_Y+1", "ALL"],
        width=12,
    )
    product_combo.pack(side=tk.LEFT, padx=(0, 10))

    ttk.Label(input_frame, text="Place:").pack(side=tk.LEFT, padx=(0, 4))
    place_var = tk.StringVar(value="PVB")
    place_combo = ttk.Combobox(
        input_frame,
        textvariable=place_var,
        values=["PVB", "VTP", "ALL"],
        width=8,
    )
    place_combo.pack(side=tk.LEFT, padx=(0, 10))

    ttk.Label(input_frame, text="Area:").pack(side=tk.LEFT, padx=(0, 4))
    area_var = tk.StringVar(value="ALL")
    area_combo = ttk.Combobox(
        input_frame,
        textvariable=area_var,
        values=["ALL", "ES", "PT"],
        width=7,
    )
    area_combo.pack(side=tk.LEFT)

    # Plot area
    plot_frame = ttk.Frame(main_frame)
    plot_frame.pack(fill=tk.BOTH, expand=True, side=tk.TOP)
    fig, ax = plt.subplots(figsize=(12, 5))
    canvas = FigureCanvasTkAgg(fig, master=plot_frame)
    canvas_widget = canvas.get_tk_widget()
    canvas_widget.pack(fill=tk.BOTH, expand=True)

    toolbar = NavigationToolbar2Tk(canvas, plot_frame)
    toolbar.update()
    canvas_widget.pack(fill=tk.BOTH, expand=True)

    # Bottom controls and log
    controls_frame = ttk.Frame(main_frame)
    controls_frame.pack(fill=tk.X, expand=False, side=tk.BOTTOM, pady=10)

    plot_button = ttk.Button(controls_frame, text="Plot Data", command=plot_data_command)
    plot_button.pack(side=tk.LEFT, padx=5)

    export_button = ttk.Button(controls_frame, text="Export to CSV", command=export_to_csv)
    export_button.pack(side=tk.LEFT, padx=5)

    text_area = tk.Text(controls_frame, height=14, wrap=tk.WORD)
    text_area.pack(fill=tk.BOTH, expand=True, side=tk.LEFT, padx=(5, 10))

    scrollbar = ttk.Scrollbar(controls_frame, orient=tk.VERTICAL, command=text_area.yview)
    scrollbar.pack(fill=tk.Y, side=tk.RIGHT)
    text_area.config(yscrollcommand=scrollbar.set)

    exit_button = ttk.Button(controls_frame, text="Exit", command=root.destroy)
    exit_button.pack(fill=tk.Y, expand=False, side=tk.RIGHT, padx=5)

    root.mainloop()


if __name__ == "__main__":
    create_gui()
