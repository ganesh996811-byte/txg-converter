import streamlit as st
import pandas as pd
import io
import re

# -----------------------------------------------------------------------------
# Page Configuration
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="Shopify to TXG CSV Converter",
    page_icon="✈️",
    layout="wide"
)

# -----------------------------------------------------------------------------
# Exact TXG Template Columns (71 Columns)
# -----------------------------------------------------------------------------
BASE_COLUMNS = [
    "reference", "to_name", "to_company", "to_line1", "to_line2",
    "to_city", "to_state", "to_postal_code", "to_country",
    "to_phone", "to_email", "weight_lb", "length_in", "width_in", "height_in"
]

MAX_ITEMS = 8
ITEM_FIELDS = [
    "description", "quantity", "value", "currency",
    "hs_code", "eor_value", "sku"
]

TXG_COLUMNS = BASE_COLUMNS + [
    f"item{i}_{field}" for i in range(1, MAX_ITEMS + 1) for field in ITEM_FIELDS
]

# -----------------------------------------------------------------------------
# Helper Functions
# -----------------------------------------------------------------------------
def clean_str(val):
    if pd.isna(val):
        return ""
    return str(val).strip()

def clean_phone(val):
    s = clean_str(val)
    if s.startswith("'"):
        s = s[1:]
    # Strip trailing .0 from numeric Excel/CSV artifacts
    if s.endswith(".0"):
        s = s[:-2]
    return s

def clean_zip(val):
    s = clean_str(val)
    if s.startswith("'"):
        s = s[1:]
    if s.endswith(".0"):
        s = s[:-2]
    return s

def grams_to_lb(grams):
    try:
        g = float(grams)
        if g <= 0:
            return None
        return round(g / 453.59237, 2)
    except (ValueError, TypeError):
        return None

def get_first_non_empty(series):
    for val in series:
        s = clean_str(val)
        if s != "":
            return s
    return ""

def convert_shopify_to_txg(
    df: pd.DataFrame,
    default_weight_lb: float,
    default_length_in: int,
    default_width_in: int,
    default_height_in: int,
    default_currency: str,
    default_hs_code: str,
    fallback_item_value: float,
    default_eor_value: float,
    weight_mode: str,
    eor_multiplier: float,
    use_eor_multiplier: bool
):
    # Ensure required columns exist safely
    if "Name" not in df.columns:
        raise ValueError("Uploaded CSV does not contain a 'Name' (Order ID) column. Please upload a standard Shopify Orders export CSV.")

    # Forward-fill Name just in case, though Shopify repeats Name on every line item row
    df = df.copy()
    df["Name"] = df["Name"].ffill()

    output_rows = []
    overflow_orders = []

    # Group by Order Name (preserving order appearance)
    grouped = df.groupby("Name", sort=False)

    for order_ref, group in grouped:
        row_data = {col: "" for col in TXG_COLUMNS}
        row_data["reference"] = clean_str(order_ref)

        # Recipient Details (taken from first non-empty row in the order)
        row_data["to_name"] = get_first_non_empty(group.get("Shipping Name", pd.Series(dtype=str)))
        row_data["to_company"] = get_first_non_empty(group.get("Shipping Company", pd.Series(dtype=str)))

        # Street lines (prefer Shipping Address1/2, fallback to Shipping Street)
        line1 = get_first_non_empty(group.get("Shipping Address1", pd.Series(dtype=str)))
        line2 = get_first_non_empty(group.get("Shipping Address2", pd.Series(dtype=str)))
        if not line1:
            line1 = get_first_non_empty(group.get("Shipping Street", pd.Series(dtype=str)))

        row_data["to_line1"] = line1
        row_data["to_line2"] = line2
        row_data["to_city"] = get_first_non_empty(group.get("Shipping City", pd.Series(dtype=str)))
        row_data["to_state"] = get_first_non_empty(group.get("Shipping Province", pd.Series(dtype=str)))
        row_data["to_postal_code"] = clean_zip(get_first_non_empty(group.get("Shipping Zip", pd.Series(dtype=str))))
        row_data["to_country"] = get_first_non_empty(group.get("Shipping Country", pd.Series(dtype=str)))
        row_data["to_phone"] = clean_phone(get_first_non_empty(group.get("Shipping Phone", pd.Series(dtype=str))))
        row_data["to_email"] = get_first_non_empty(group.get("Email", pd.Series(dtype=str)))

        # Weight calculation (Shopify exports lineitem grams / total weight)
        order_weight_lb = default_weight_lb
        if weight_mode == "Calculate from Shopify Grams (fallback to default)":
            total_grams = 0.0
            if "Lineitem grams" in group.columns:
                for _, item_row in group.iterrows():
                    g = pd.to_numeric(item_row.get("Lineitem grams", 0), errors="coerce")
                    q = pd.to_numeric(item_row.get("Lineitem quantity", 1), errors="coerce")
                    if pd.notna(g) and pd.notna(q) and g > 0:
                        total_grams += float(g) * float(q)
            if total_grams > 0:
                order_weight_lb = round(total_grams / 453.59237, 2)

        row_data["weight_lb"] = order_weight_lb
        row_data["length_in"] = default_length_in
        row_data["width_in"] = default_width_in
        row_data["height_in"] = default_height_in

        # Line Items (filter rows with a Lineitem name)
        if "Lineitem name" in group.columns:
            items_df = group[group["Lineitem name"].notna() & (group["Lineitem name"].astype(str).str.strip() != "")]
        else:
            items_df = pd.DataFrame()

        if len(items_df) > MAX_ITEMS:
            overflow_orders.append((clean_str(order_ref), len(items_df)))

        currency_val = get_first_non_empty(group.get("Currency", pd.Series(dtype=str))) or default_currency

        for idx, (_, item_row) in enumerate(items_df.head(MAX_ITEMS).iterrows(), start=1):
            desc = clean_str(item_row.get("Lineitem name", ""))
            # Quantity
            qty_raw = pd.to_numeric(item_row.get("Lineitem quantity", 1), errors="coerce")
            qty = int(qty_raw) if pd.notna(qty_raw) and qty_raw > 0 else 1

            # Value (unit price)
            price_raw = pd.to_numeric(item_row.get("Lineitem price", fallback_item_value), errors="coerce")
            if pd.isna(price_raw) or price_raw <= 0:
                val = fallback_item_value
            else:
                val = round(float(price_raw), 2)

            # SKU
            sku = clean_str(item_row.get("Lineitem sku", ""))

            # EOR Value
            if use_eor_multiplier:
                eor_val = round(val * eor_multiplier, 2)
            else:
                eor_val = default_eor_value

            row_data[f"item{idx}_description"] = desc
            row_data[f"item{idx}_quantity"] = qty
            row_data[f"item{idx}_value"] = val
            row_data[f"item{idx}_currency"] = currency_val
            row_data[f"item{idx}_hs_code"] = default_hs_code
            row_data[f"item{idx}_eor_value"] = eor_val
            row_data[f"item{idx}_sku"] = sku

        output_rows.append(row_data)

    return pd.DataFrame(output_rows, columns=TXG_COLUMNS), overflow_orders


# -----------------------------------------------------------------------------
# Sidebar Settings (Mirroring ShipGlobal Converter Layout)
# -----------------------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Converter Settings")

    st.subheader("📦 Package Defaults")
    weight_mode = st.radio(
        "Weight Source",
        options=[
            "Calculate from Shopify Grams (fallback to default)",
            "Always use Default Weight (lb)"
        ],
        index=0
    )
    default_weight_lb = st.number_input("Default Weight (lb)", min_value=0.1, value=1.0, step=0.1)

    col_d1, col_d2, col_d3 = st.columns(3)
    with col_d1:
        default_length_in = st.number_input("Length (in)", min_value=1, value=1, step=1)
    with col_d2:
        default_width_in = st.number_input("Width (in)", min_value=1, value=1, step=1)
    with col_d3:
        default_height_in = st.number_input("Height (in)", min_value=1, value=1, step=1)

    st.divider()
    st.subheader("💰 Product Fallbacks")
    default_currency = st.text_input("Default Currency", value="CAD")
    default_hs_code = st.text_input("Default HS Code", value="30049011")
    fallback_item_value = st.number_input("Fallback Unit Value", min_value=0.0, value=5.0, step=1.0)

    use_eor_multiplier = st.checkbox("Calculate EOR Value from Item Price", value=False)
    if use_eor_multiplier:
        eor_multiplier = st.number_input("EOR Multiplier (e.g. FX rate)", min_value=0.1, value=60.0, step=1.0)
        default_eor_value = 0.0
    else:
        eor_multiplier = 1.0
        default_eor_value = st.number_input("Default EOR Value", min_value=0.0, value=100.0, step=10.0)

# -----------------------------------------------------------------------------
# Main App UI
# -----------------------------------------------------------------------------
st.title("✈️ Shopify to TXG CSV Converter")
st.write(
    "Easily map, clean, and format your Shopify order export CSVs for direct bulk upload to **TXG** "
    "(supporting up to 8 line items per shipment, exact 71-column TXG template)."
)

uploaded_file = st.file_uploader(
    "Upload Shopify Export CSV File",
    type=["csv"],
    help="Export your orders from Shopify Admin -> Orders -> Export (CSV for Excel, Numbers, or other spreadsheet programs)."
)

if uploaded_file is not None:
    try:
        shopify_df = pd.read_csv(uploaded_file, dtype=str)
        st.success(f"Loaded `{uploaded_file.name}` ({len(shopify_df)} rows).")

        converted_df, overflow_orders = convert_shopify_to_txg(
            df=shopify_df,
            default_weight_lb=default_weight_lb,
            default_length_in=default_length_in,
            default_width_in=default_width_in,
            default_height_in=default_height_in,
            default_currency=default_currency,
            default_hs_code=default_hs_code,
            fallback_item_value=fallback_item_value,
            default_eor_value=default_eor_value,
            weight_mode=weight_mode,
            eor_multiplier=eor_multiplier,
            use_eor_multiplier=use_eor_multiplier
        )

        # Summary metrics
        m1, m2, m3 = st.columns(3)
        m1.metric("Total Orders Mapped", len(converted_df))
        m2.metric("Unique Destination Countries", converted_df["to_country"].replace("", pd.NA).dropna().nunique())
        m3.metric("Overflow Orders (>8 items)", len(overflow_orders))

        if overflow_orders:
            overflow_list = ", ".join([f"{ref} ({cnt} items)" for ref, cnt in overflow_orders])
            st.warning(
                f"⚠️ The following orders have more than 8 line items and were truncated to `item8_*` "
                f"to match the TXG template: **{overflow_list}**."
            )

        st.subheader("Preview Converted TXG CSV")
        st.dataframe(converted_df, use_container_width=True)

        # Download CSV
        csv_buffer = io.StringIO()
        converted_df.to_csv(csv_buffer, index=False)
        st.download_button(
            label="📥 Download TXG Bulk Upload CSV",
            data=csv_buffer.getvalue(),
            file_name="txg-shipments-converted.csv",
            mime="text/csv",
            type="primary"
        )

    except Exception as e:
        st.error(f"Error processing file: {e}")
else:
    st.info("Upload a Shopify Orders CSV above to generate your TXG bulk shipment file.")
