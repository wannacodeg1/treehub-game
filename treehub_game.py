"""
Woodland Steward - A Tree Growth Management Game
Built from real forestry data in TREEHUB (Woodland2002 Access DB).
Each turn = 1 year. Choose activities that help or hurt your trees.
"""

import streamlit as st
import altair as alt
import pandas as pd
import random

# ─────────────────────────────────────────────────────────────
# DATA LAYER  –  load real data from TREEHUB tables
# ─────────────────────────────────────────────────────────────

@st.cache_data(ttl=600)
def load_data():
    """Load reference data from Snowflake TREEHUB tables."""
    from snowflake.snowpark.context import get_active_session
    session = get_active_session()

    species_df = session.sql("""
        SELECT TYPE,
               ROUND(AVG(CASE WHEN span > 0 THEN (last_dbh - first_dbh)/span END), 4) AS avg_growth,
               ROUND(MIN(CASE WHEN span > 0 THEN (last_dbh - first_dbh)/span END), 4) AS min_growth,
               ROUND(MAX(CASE WHEN span > 0 THEN (last_dbh - first_dbh)/span END), 4) AS max_growth,
               COUNT(*) AS sample_trees
        FROM (
            SELECT m.TREE_ID, t.TYPE,
                   MIN(m.DBH) AS first_dbh, MAX(m.DBH) AS last_dbh,
                   DATEDIFF('year', MIN(m.DATE), MAX(m.DATE)) AS span
            FROM TREEHUB.PUBLIC.MEASUREMENT m
            JOIN TREEHUB.PUBLIC.TREE_DIM t ON m.TREE_ID = t.TREE_ID
            GROUP BY m.TREE_ID, t.TYPE
            HAVING COUNT(*) >= 2
        )
        GROUP BY TYPE
        ORDER BY sample_trees DESC
    """).to_pandas()

    x01_df = session.sql("""
        SELECT YEAR(DATE) AS YEAR, DBH, HEIGHT
        FROM TREEHUB.PUBLIC.MEASUREMENT
        WHERE TREE_ID = 'X01'
        ORDER BY DATE
    """).to_pandas()

    stands_df = session.sql("""
        SELECT STAND, ACRES FROM TREEHUB.PUBLIC.STAND
        WHERE ACRES > 0
        ORDER BY STAND
    """).to_pandas()

    soil_df = session.sql("""
        SELECT SOIL_TYPE_CODE, SOIL_TYPE_NAME FROM TREEHUB.PUBLIC.SOIL_TYPE_DIM
    """).to_pandas()

    all_species = session.sql("""
        SELECT TYPE, COUNT(*) AS CNT
        FROM TREEHUB.PUBLIC.TREE_DIM
        GROUP BY TYPE ORDER BY CNT DESC
    """).to_pandas()

    return species_df, x01_df, stands_df, soil_df, all_species


@st.cache_data(ttl=600)
def load_dashboard_data():
    """Load aggregated metrics for the top-level dashboard."""
    from snowflake.snowpark.context import get_active_session
    session = get_active_session()

    summary = session.sql("""
        SELECT
          (SELECT COUNT(*) FROM TREEHUB.PUBLIC.TREE_DIM) AS total_trees,
          (SELECT COUNT(*) FROM TREEHUB.PUBLIC.MEASUREMENT) AS total_measurements,
          (SELECT COUNT(DISTINCT TYPE) FROM TREEHUB.PUBLIC.TREE_DIM) AS species_count,
          (SELECT COUNT(*) FROM TREEHUB.PUBLIC.STAND WHERE ACRES > 0) AS stands,
          (SELECT SUM(ACRES) FROM TREEHUB.PUBLIC.STAND WHERE ACRES > 0) AS total_acres,
          (SELECT COUNT(*) FROM TREEHUB.FIA.FIA_GROWTH) AS fia_records,
          (SELECT COUNT(DISTINCT STATECD) FROM TREEHUB.FIA.FIA_GROWTH) AS fia_states,
          (SELECT YEAR(MIN(DATE)) FROM TREEHUB.PUBLIC.MEASUREMENT) AS year_start,
          (SELECT YEAR(MAX(DATE)) FROM TREEHUB.PUBLIC.MEASUREMENT) AS year_end
    """).to_pandas()

    species_dist = session.sql("""
        SELECT TYPE AS SPECIES, COUNT(*) AS TREE_COUNT
        FROM TREEHUB.PUBLIC.TREE_DIM
        GROUP BY TYPE ORDER BY TREE_COUNT DESC
    """).to_pandas()

    stand_acres = session.sql("""
        SELECT STAND, ACRES
        FROM TREEHUB.PUBLIC.STAND
        WHERE ACRES > 0
        ORDER BY ACRES DESC
    """).to_pandas()

    return summary, species_dist, stand_acres


# ─────────────────────────────────────────────────────────────
# GAME CONSTANTS  –  calibrated from real data
# ─────────────────────────────────────────────────────────────

# Base annual DBH growth (inches) per species — from real measurements
SPECIES_BASE_GROWTH = {
    "Black Walnut":  0.23,
    "Black Cherry":  0.24,
    "Red Oak":       0.22,
    "White Oak":     0.18,
    "Sugar Maple":   0.20,
    "Poplar":        0.30,
    "Persimmon":     0.15,
    "White Pine":    0.35,
    "Red Pine":      0.32,
    "White Ash":     0.20,
    "Hickory":       0.16,
    "Austrian Pine": 0.30,
    "White Spruce":  0.25,
}

# Soil modifiers (multiplicative)
SOIL_MODIFIER = {
    "Or":  1.10,   # Orrville — rich floodplain soil
    "WgC": 0.95,   # Wellston-Guernsey — moderate
    "WrD": 1.00,   # Westmoreland-Guernsey baseline
    "WrE": 0.90,   # Westmoreland-Guernsey steeper slope
}

# Timber value per board-foot (simplified Doyle scale estimation)
TIMBER_VALUE_PER_BF = {
    "Black Walnut":  2.50,
    "Black Cherry":  1.80,
    "Red Oak":       1.20,
    "White Oak":     1.40,
    "Sugar Maple":   1.00,
    "Poplar":        0.50,
    "Persimmon":     0.30,
    "White Pine":    0.60,
    "Red Pine":      0.55,
    "White Ash":     0.80,
    "Hickory":       0.70,
    "Austrian Pine": 0.50,
    "White Spruce":  0.45,
}

# ── ACTIONS ──
# Each action: (display, cost$, growth_mult, health_delta, description, risk_event_chance)
ACTIONS = {
    "Pruning": {
        "cost": 45, "growth_mult": 1.15, "health_delta": 5,
        "desc": "Remove lower branches to improve form and wood quality. Boosts grade and growth.",
        "icon": "scissors", "risk": 0.05,
    },
    "Thinning": {
        "cost": 80, "growth_mult": 1.25, "health_delta": 3,
        "desc": "Remove competing trees so your crop trees grow faster. High reward.",
        "icon": "axe", "risk": 0.10,
    },
    "Fertilization": {
        "cost": 60, "growth_mult": 1.20, "health_delta": 8,
        "desc": "Apply nutrients to boost vigor and growth rate.",
        "icon": "seedling", "risk": 0.02,
    },
    "Herbicide Control": {
        "cost": 35, "growth_mult": 1.10, "health_delta": 4,
        "desc": "Eliminate competing weeds and invasive plants.",
        "icon": "spray-can", "risk": 0.08,
    },
    "Vine Control": {
        "cost": 25, "growth_mult": 1.08, "health_delta": 6,
        "desc": "Remove grape vines that strangle and deform trees.",
        "icon": "leaf", "risk": 0.03,
    },
    "Controlled Burn": {
        "cost": 50, "growth_mult": 1.12, "health_delta": -5,
        "desc": "Burn understory to reduce competition. Risky but effective long-term.",
        "icon": "fire", "risk": 0.20,
    },
    "Planting": {
        "cost": 70, "growth_mult": 1.0, "health_delta": 10,
        "desc": "Plant new seedlings to increase stand density and future value.",
        "icon": "tree", "risk": 0.0,
    },
    "Do Nothing": {
        "cost": 0, "growth_mult": 0.85, "health_delta": -8,
        "desc": "Skip this season. Vines creep in, competition increases, health declines.",
        "icon": "clock", "risk": 0.15,
    },
}

# Random events
RISK_EVENTS = [
    {"name": "Ice Storm", "growth_mult": 0.70, "health_delta": -15, "msg": "An ice storm damaged branches and set growth back."},
    {"name": "Drought", "growth_mult": 0.75, "health_delta": -10, "msg": "A summer drought stressed the trees significantly."},
    {"name": "Insect Outbreak", "growth_mult": 0.80, "health_delta": -12, "msg": "Borers or defoliators attacked the stand."},
    {"name": "Windstorm", "growth_mult": 0.65, "health_delta": -18, "msg": "High winds toppled weaker trees and broke crowns."},
]

BONUS_EVENTS = [
    {"name": "Ideal Growing Season", "growth_mult": 1.30, "health_delta": 5, "msg": "Perfect rainfall and temperatures boosted growth."},
    {"name": "Beneficial Fungi", "growth_mult": 1.15, "health_delta": 8, "msg": "Mycorrhizal fungi colonized the root zone, aiding nutrient uptake."},
]


# ─────────────────────────────────────────────────────────────
# GAME ENGINE
# ─────────────────────────────────────────────────────────────

def estimate_board_feet(dbh_inches):
    """Simplified Doyle log scale: BF = (D-4)^2 * L / 16, assume L=16ft log."""
    if dbh_inches < 10:
        return 0
    return max(0, ((dbh_inches - 4) ** 2))


def init_game(species, stand, soil, num_trees):
    """Initialize game state."""
    base_growth = SPECIES_BASE_GROWTH.get(species, 0.22)
    soil_mod = SOIL_MODIFIER.get(soil, 1.0)
    return {
        "species": species,
        "stand": stand,
        "soil": soil,
        "soil_mod": soil_mod,
        "num_trees": num_trees,
        "base_growth": base_growth,
        "year": 0,
        "dbh": 4.0,           # start as a 4-inch sapling
        "height": 10,         # feet
        "health": 80,         # 0-100 scale
        "grade": "C",         # C -> B -> A as pruning accumulates
        "total_cost": 0.0,
        "history": [],        # list of {year, dbh, height, health, action, event, cost}
        "game_over": False,
        "pruning_count": 0,
        "thinning_count": 0,
    }


def advance_year(state, action_name):
    """Process one year of growth based on the chosen action."""
    action = ACTIONS[action_name]
    year = state["year"] + 1

    # Base growth modified by soil and action
    growth_mult = action["growth_mult"] * state["soil_mod"]

    # Check for random events
    event_msg = None
    event_name = None
    roll = random.random()

    # Risk events (bad)
    if roll < action["risk"]:
        evt = random.choice(RISK_EVENTS)
        growth_mult *= evt["growth_mult"]
        state["health"] = max(0, state["health"] + evt["health_delta"])
        event_msg = evt["msg"]
        event_name = evt["name"]
    # Bonus events (good) — 10% chance
    elif roll > 0.90:
        evt = random.choice(BONUS_EVENTS)
        growth_mult *= evt["growth_mult"]
        state["health"] = min(100, state["health"] + evt["health_delta"])
        event_msg = evt["msg"]
        event_name = evt["name"]

    # Health affects growth
    health_factor = max(0.3, state["health"] / 100.0)

    # Calculate DBH growth
    dbh_growth = state["base_growth"] * growth_mult * health_factor
    # Add slight randomness
    dbh_growth *= random.uniform(0.85, 1.15)

    new_dbh = state["dbh"] + dbh_growth

    # Height growth (correlated, slows as tree matures)
    if state["height"] < 32:
        height_growth = max(0, (32 - state["height"]) * 0.08 * health_factor)
        new_height = min(50, state["height"] + height_growth)
    else:
        new_height = state["height"] + random.uniform(0, 0.3)

    # Apply health delta from action
    new_health = max(0, min(100, state["health"] + action["health_delta"]))

    # Track pruning for grade improvement
    if action_name == "Pruning":
        state["pruning_count"] += 1
    if action_name == "Thinning":
        state["thinning_count"] += 1

    # Grade improvement based on pruning history
    if state["pruning_count"] >= 5:
        grade = "A"
    elif state["pruning_count"] >= 2:
        grade = "B"
    else:
        grade = "C"

    # Cost
    cost = action["cost"] * (state["num_trees"] / 10.0)

    # Update state
    state["year"] = year
    state["dbh"] = round(new_dbh, 2)
    state["height"] = round(new_height, 1)
    state["health"] = new_health
    state["grade"] = grade
    state["total_cost"] += cost

    state["history"].append({
        "year": year,
        "dbh": state["dbh"],
        "height": state["height"],
        "health": state["health"],
        "action": action_name,
        "event": event_name,
        "event_msg": event_msg,
        "cost": round(cost, 2),
        "grade": grade,
    })

    # Game over if health hits 0
    if state["health"] <= 0:
        state["game_over"] = True

    return state


def calculate_timber_value(state):
    """Estimate total timber value of the stand."""
    bf = estimate_board_feet(state["dbh"])
    price = TIMBER_VALUE_PER_BF.get(state["species"], 0.50)
    grade_mult = {"A": 1.5, "B": 1.2, "C": 1.0}.get(state["grade"], 1.0)
    return round(bf * price * grade_mult * state["num_trees"], 2)


def calculate_score(state):
    """Final score = timber value - total costs."""
    return round(calculate_timber_value(state) - state["total_cost"], 2)


# ─────────────────────────────────────────────────────────────
# STREAMLIT UI
# ─────────────────────────────────────────────────────────────

st.set_page_config(page_title="Woodland Steward", page_icon="\U0001F333", layout="wide")

st.markdown("""
<style>
    .metric-card {
        background: linear-gradient(135deg, #1a472a 0%, #2d5a3f 100%);
        border-radius: 12px; padding: 16px; text-align: center; color: white;
    }
    .metric-card h3 { margin: 0; font-size: 14px; opacity: 0.8; }
    .metric-card h1 { margin: 4px 0 0 0; font-size: 28px; }
    .action-btn { border-radius: 8px; }
    .event-bad { background-color: #ffebee; border-left: 4px solid #c62828; padding: 10px; border-radius: 4px; margin: 6px 0; }
    .event-good { background-color: #e8f5e9; border-left: 4px solid #2e7d32; padding: 10px; border-radius: 4px; margin: 6px 0; }
</style>
""", unsafe_allow_html=True)

# Load data
try:
    species_df, x01_df, stands_df, soil_df, all_species = load_data()
    data_loaded = True
except Exception:
    data_loaded = False
    species_df = pd.DataFrame()
    x01_df = pd.DataFrame()
    stands_df = pd.DataFrame({"STAND": ["D","E","G","H","I","J","M","N"], "ACRES": [4,1,4,2,4,11,9,4]})
    soil_df = pd.DataFrame({"SOIL_TYPE_CODE": ["Or","WgC","WrD","WrE"], "SOIL_TYPE_NAME": ["Orrville","Wellston-Guernsey","Westmoreland-Guernsey","Westmoreland-Guernsey"]})
    all_species = pd.DataFrame({"TYPE": list(SPECIES_BASE_GROWTH.keys()), "CNT": [83,32,6,2,3,1,2,10,8,5,4,3,3]})


# ── SIDEBAR: Game Setup ──
st.sidebar.title("\U0001F333 Woodland Steward")
st.sidebar.markdown("*Manage your woodland. Grow valuable timber.*")
st.sidebar.divider()

if "game" not in st.session_state:
    st.session_state.game = None

# Setup form
if st.session_state.game is None or st.session_state.game.get("game_over"):
    st.sidebar.subheader("New Game Setup")

    species_list = all_species["TYPE"].tolist() if not all_species.empty else list(SPECIES_BASE_GROWTH.keys())
    species = st.sidebar.selectbox("Tree Species", species_list, index=0)

    stand_list = stands_df["STAND"].tolist() if not stands_df.empty else ["D","G","I","J","M"]
    stand = st.sidebar.selectbox("Stand", stand_list, index=0)

    soil_list = soil_df["SOIL_TYPE_CODE"].tolist()
    soil_names = soil_df["SOIL_TYPE_NAME"].tolist()
    soil_options = [f"{c} ({n})" for c, n in zip(soil_list, soil_names)]
    soil_idx = st.sidebar.selectbox("Soil Type", range(len(soil_options)), format_func=lambda i: soil_options[i], index=2)
    soil = soil_list[soil_idx]

    num_trees = st.sidebar.slider("Number of Trees", 5, 50, 20)
    game_length = st.sidebar.slider("Game Length (years)", 5, 30, 15)
    st.session_state.game_length = game_length

    if st.sidebar.button("\U0001F331 Start New Game", use_container_width=True):
        st.session_state.game = init_game(species, stand, soil, num_trees)

    # Show intro
    st.title("\U0001F333 Woodland Steward")
    st.markdown("A tree growth management game built on **real forestry data** from Hocking County, Ohio.")

    # ── DASHBOARD ──
    # Load dashboard data
    try:
        dash_summary, dash_species, dash_stands = load_dashboard_data()
        dash_loaded = True
    except Exception:
        dash_loaded = False

    if dash_loaded and not dash_summary.empty:
        row = dash_summary.iloc[0]
        years_span = int(row["YEAR_END"]) - int(row["YEAR_START"])

        # Key metrics row
        st.markdown("#### Dataset at a Glance")
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Trees Tracked", f"{int(row['TOTAL_TREES']):,}")
        m2.metric("Measurements", f"{int(row['TOTAL_MEASUREMENTS']):,}")
        m3.metric("Species", int(row["SPECIES_COUNT"]))
        m4.metric("Farm Acreage", f"{int(row['TOTAL_ACRES'])} ac")
        m5.metric("Years of Data", years_span)

        # Data source cards
        st.markdown("---")
        src1, src2 = st.columns(2)
        with src1:
            st.markdown("""
**Local Farm Data** — *Whispering Pines Tree Farm*
- Location: Hocking County, Ohio
- Period: 1970 – 2017
- 129 trees across 8 managed stands
- 7 hardwood & softwood species
- Soil-specific growth tracking
            """)
        with src2:
            st.markdown(f"""
**USDA National Data** — *Forest Service FIA Program*
- {int(row['FIA_RECORDS']):,} growth measurements
- {int(row['FIA_STATES'])} states (OH, MN, GA, OR, CO)
- 5 climate zones compared
- Independent validation of farm performance
- Source: FIA DataMart
            """)

        # Visualization row
        st.markdown("---")
        v1, v2 = st.columns(2)
        with v1:
            st.markdown("**Species Distribution** (trees on farm)")
            sp_chart = alt.Chart(dash_species).mark_bar(
                cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#2e7d32"
            ).encode(
                x=alt.X("TREE_COUNT:Q", title="Number of Trees"),
                y=alt.Y("SPECIES:N", title="", sort="-x"),
                tooltip=["SPECIES", "TREE_COUNT"]
            ).properties(height=220)
            st.altair_chart(sp_chart, use_container_width=True)

        with v2:
            st.markdown("**Stand Acreage**")
            stand_chart = alt.Chart(dash_stands).mark_bar(
                cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#1565c0"
            ).encode(
                x=alt.X("ACRES:Q", title="Acres"),
                y=alt.Y("STAND:N", title="Stand", sort="-x"),
                tooltip=["STAND", "ACRES"]
            ).properties(height=220)
            st.altair_chart(stand_chart, use_container_width=True)

        st.markdown("---")

    # Game instructions in expander
    with st.expander("How to Play", expanded=False):
        st.markdown("""
**Welcome, Woodland Manager!**

You've inherited a stand of trees on **Whispering Pines Tree Farm**.
Your goal: **grow valuable timber** over the next several years by making smart management choices.

- Each turn is **one year**. Pick an action each year.
- Actions affect **growth rate**, **tree health**, and **costs**.
- Random events (storms, drought, ideal seasons) can help or hurt.
- Your **score** = timber value at harvest minus total management costs.

Growth rates are calibrated from real forestry data collected at this farm since 1970.

*Configure your game in the sidebar and click **Start New Game**.*
        """)

    # Show real data insights
    if data_loaded and not all_species.empty:
        st.subheader("\U0001F4CA Real Growth Data from the Farm")
        col1, col2 = st.columns(2)

        with col1:
            st.markdown("**Annual DBH Growth by Species**")
            # Build a complete table: measured data where available, defaults otherwise
            rows = []
            measured = {}
            if not species_df.empty:
                for _, r in species_df.iterrows():
                    measured[r["TYPE"]] = {
                        "avg": r.get("AVG_GROWTH", None),
                        "trees": int(r.get("SAMPLE_TREES", 0)),
                    }
            for _, r in all_species.iterrows():
                sp = r["TYPE"]
                tree_count = int(r["CNT"])
                if sp in measured and measured[sp]["avg"] is not None:
                    avg_g = round(measured[sp]["avg"], 3)
                    source = "Measured"
                else:
                    avg_g = SPECIES_BASE_GROWTH.get(sp, 0.22)
                    source = "Estimated"
                rows.append({
                    "Species": sp,
                    "Trees on Farm": tree_count,
                    "Avg Growth (in/yr)": avg_g,
                    "Source": source,
                })
            chart_data = pd.DataFrame(rows)
            st.dataframe(chart_data.reset_index(drop=True), use_container_width=True)

        with col2:
            if not x01_df.empty:
                st.markdown("**Tree X01 (Black Cherry, Grade 1) — 32 Years of Growth**")
                c = alt.Chart(x01_df).mark_line(point=True, color="#2e7d32").encode(
                    x=alt.X("YEAR:Q", title="Year"),
                    y=alt.Y("DBH:Q", title="DBH (inches)", scale=alt.Scale(domain=[6, 20])),
                    tooltip=["YEAR", "DBH", "HEIGHT"]
                ).properties(height=250)
                st.altair_chart(c, use_container_width=True)

    # National benchmarks on welcome screen
    if data_loaded:
        st.subheader("National Growth Benchmarks (USDA Forest Service)")
        try:
            from snowflake.snowpark.context import get_active_session
            session = get_active_session()
            national_df = session.sql("""
                SELECT SPECIES, CLIMATE_ZONE, AVG_ANNUAL_GROWTH, SAMPLE_SIZE
                FROM TREEHUB.PUBLIC.FIA_GROWTH_BENCHMARKS
                WHERE SAMPLE_SIZE >= 10
                ORDER BY SPECIES, AVG_ANNUAL_GROWTH DESC
            """).to_pandas()

            if not national_df.empty:
                st.markdown("""
Growth rates from **15,000+ trees** measured by the USDA Forest Service
across 5 US climate zones. See how climate affects tree growth:
                """)

                # Grouped bar chart
                nat_chart = alt.Chart(national_df).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
                    x=alt.X("SPECIES:N", title="Species", sort="-y"),
                    y=alt.Y("AVG_ANNUAL_GROWTH:Q", title="Avg Annual Growth (in/yr)"),
                    color=alt.Color("CLIMATE_ZONE:N", title="Climate Zone",
                        scale=alt.Scale(scheme="tableau10")),
                    tooltip=["SPECIES", "CLIMATE_ZONE", "AVG_ANNUAL_GROWTH", "SAMPLE_SIZE"]
                ).properties(height=350, title="Tree Growth by Species and Climate Zone (USDA FIA)")
                st.altair_chart(nat_chart, use_container_width=True)

                st.caption("Source: USDA Forest Service FIA DataMart — OH, MN, GA, OR, CO data")
        except Exception:
            pass

    st.stop()

# ── ACTIVE GAME ──
game = st.session_state.game
game_length = st.session_state.get("game_length", 15)

# Sidebar stats
st.sidebar.subheader("Game Status")
st.sidebar.metric("Year", f"{game['year']} / {game_length}")
st.sidebar.metric("Species", game["species"])
st.sidebar.metric("Stand", game["stand"])
st.sidebar.metric("Trees", game["num_trees"])
st.sidebar.divider()
st.sidebar.metric("DBH", f"{game['dbh']}\"")
st.sidebar.metric("Height", f"{game['height']} ft")
st.sidebar.metric("Grade", game["grade"])
st.sidebar.metric("Health", f"{game['health']}%")
st.sidebar.metric("Total Costs", f"${game['total_cost']:,.0f}")
timber_val = calculate_timber_value(game)
st.sidebar.metric("Timber Value", f"${timber_val:,.0f}")
st.sidebar.metric("Net Score", f"${calculate_score(game):,.0f}")
st.sidebar.divider()

if st.sidebar.button("\U0001F504 Reset Game"):
    st.session_state.game = None

# ── Check if game is complete ──
if game["year"] >= game_length or game["game_over"]:
    st.title("\U0001F3C6 Game Over — Final Results")

    if game["health"] <= 0:
        st.error("Your stand died due to neglect and accumulated damage.")
    else:
        st.success(f"You managed your woodland for {game['year']} years!")

    # Final metrics
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Final DBH", f"{game['dbh']}\"")
    c2.metric("Timber Value", f"${timber_val:,.0f}")
    c3.metric("Total Costs", f"${game['total_cost']:,.0f}")
    score = calculate_score(game)
    c4.metric("Final Score", f"${score:,.0f}", delta=f"{'Profit' if score > 0 else 'Loss'}")

    # Rating
    if score > 5000:
        st.balloons()
        st.markdown("### \U0001F31F Master Forester! Exceptional woodland management.")
    elif score > 2000:
        st.markdown("### \U0001F332 Skilled Steward! Your trees thrived under your care.")
    elif score > 0:
        st.markdown("### \U0001F333 Decent Manager. Room to improve, but you turned a profit.")
    else:
        st.markdown("### \U0001F634 Struggling Start. Try different strategies next time.")

    # Growth history chart
    st.subheader("Growth History")
    if game["history"]:
        hist_df = pd.DataFrame(game["history"])

        col_a, col_b = st.columns(2)
        with col_a:
            dbh_chart = alt.Chart(hist_df).mark_area(
                line={"color": "#2e7d32"}, color=alt.Gradient(
                    gradient="linear", stops=[
                        alt.GradientStop(color="#e8f5e9", offset=0),
                        alt.GradientStop(color="#2e7d32", offset=1)
                    ], x1=1, x2=1, y1=1, y2=0
                )
            ).encode(
                x=alt.X("year:Q", title="Year"),
                y=alt.Y("dbh:Q", title="DBH (inches)", scale=alt.Scale(zero=False)),
                tooltip=["year", "dbh", "action", "event"]
            ).properties(title="DBH Growth Over Time", height=300)
            st.altair_chart(dbh_chart, use_container_width=True)

        with col_b:
            health_chart = alt.Chart(hist_df).mark_bar(
                cornerRadiusTopLeft=3, cornerRadiusTopRight=3
            ).encode(
                x=alt.X("year:O", title="Year"),
                y=alt.Y("health:Q", title="Health %", scale=alt.Scale(domain=[0, 100])),
                color=alt.condition(
                    alt.datum.health > 50,
                    alt.value("#4caf50"),
                    alt.value("#f44336")
                ),
                tooltip=["year", "health", "action", "event"]
            ).properties(title="Stand Health Over Time", height=300)
            st.altair_chart(health_chart, use_container_width=True)

        # Compare to real X01 if Black Cherry
        if data_loaded and not x01_df.empty:
            st.subheader("Your Growth vs. Real Tree X01 (Black Cherry, 32yr history)")
            your_data = hist_df[["year", "dbh"]].copy()
            your_data["source"] = "Your Tree"
            your_data.columns = ["year", "dbh", "source"]

            x01_norm = x01_df.copy()
            x01_norm["year"] = x01_norm["YEAR"] - x01_norm["YEAR"].min()
            x01_norm = x01_norm[x01_norm["year"] <= game_length]
            x01_compare = x01_norm[["year", "DBH"]].copy()
            x01_compare["source"] = "Real Tree X01"
            x01_compare.columns = ["year", "dbh", "source"]

            combined = pd.concat([your_data, x01_compare], ignore_index=True)
            compare_chart = alt.Chart(combined).mark_line(point=True).encode(
                x=alt.X("year:Q", title="Year"),
                y=alt.Y("dbh:Q", title="DBH (inches)", scale=alt.Scale(zero=False)),
                color=alt.Color("source:N", scale=alt.Scale(
                    domain=["Your Tree", "Real Tree X01"],
                    range=["#1565c0", "#2e7d32"]
                )),
                strokeDash=alt.StrokeDash("source:N"),
                tooltip=["year", "dbh", "source"]
            ).properties(title="Your Growth vs. Real Data", height=300)
            st.altair_chart(compare_chart, use_container_width=True)

        # National Comparison — USDA FIA benchmarks
        st.subheader("National Comparison (USDA Forest Service Data)")
        try:
            from snowflake.snowpark.context import get_active_session
            session = get_active_session()
            benchmarks = session.sql(f"""
                SELECT SPECIES, STATE_ABBR, CLIMATE_ZONE, AVG_ANNUAL_GROWTH,
                       P25_GROWTH, MEDIAN_GROWTH, P75_GROWTH, SAMPLE_SIZE
                FROM TREEHUB.PUBLIC.FIA_GROWTH_BENCHMARKS
                WHERE SPECIES = '{game["species"]}'
                ORDER BY AVG_ANNUAL_GROWTH DESC
            """).to_pandas()

            if not benchmarks.empty:
                # Calculate player's actual annual growth
                player_annual_growth = (game["dbh"] - 4.0) / max(game["year"], 1)

                st.markdown(f"""
Your **{game['species']}** grew **{player_annual_growth:.3f} in/yr** over {game['year']} years.
Here's how that compares to trees across the US (from USDA Forest Inventory & Analysis):
                """)

                # Build comparison data
                comparison_rows = []
                for _, row in benchmarks.iterrows():
                    comparison_rows.append({
                        "Region": f"{row['STATE_ABBR']} - {row['CLIMATE_ZONE']}",
                        "Avg Growth (in/yr)": row["AVG_ANNUAL_GROWTH"],
                        "Source": "USDA FIA"
                    })
                comparison_rows.append({
                    "Region": "Your Tree (Game)",
                    "Avg Growth (in/yr)": round(player_annual_growth, 4),
                    "Source": "Your Game"
                })
                comp_df = pd.DataFrame(comparison_rows)

                # Bar chart comparing growth rates
                bar_chart = alt.Chart(comp_df).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
                    x=alt.X("Avg Growth (in/yr):Q", title="Avg Annual DBH Growth (inches/year)"),
                    y=alt.Y("Region:N", sort="-x", title=""),
                    color=alt.condition(
                        alt.datum.Source == "Your Game",
                        alt.value("#1565c0"),
                        alt.value("#4caf50")
                    ),
                    tooltip=["Region", "Avg Growth (in/yr)", "Source"]
                ).properties(title=f"{game['species']} Growth: Your Tree vs. National Data", height=250)
                st.altair_chart(bar_chart, use_container_width=True)

                # Detail table
                detail_rows = []
                for _, row in benchmarks.iterrows():
                    pct = "Top 25%" if player_annual_growth >= row["P75_GROWTH"] else \
                          "Top 50%" if player_annual_growth >= row["MEDIAN_GROWTH"] else \
                          "Below Median"
                    detail_rows.append({
                        "Climate Zone": row["CLIMATE_ZONE"],
                        "State": row["STATE_ABBR"],
                        "FIA Avg": f"{row['AVG_ANNUAL_GROWTH']:.3f}",
                        "FIA Median": f"{row['MEDIAN_GROWTH']:.3f}",
                        "Your Rank": pct,
                        "Sample Trees": int(row["SAMPLE_SIZE"]),
                    })
                st.dataframe(pd.DataFrame(detail_rows).reset_index(drop=True), use_container_width=True)

                st.caption("Data source: USDA Forest Service, Forest Inventory & Analysis (FIA) National Program. "
                          "Growth rates from remeasured trees in OH, MN, GA, OR, CO representing 5 climate zones.")
            else:
                st.info(f"No national benchmark data available for {game['species']}.")
        except Exception as e:
            st.info(f"National comparison unavailable: {e}")

        # Action log
        st.subheader("Action Log")
        log_df = hist_df[["year", "action", "event", "cost", "dbh", "health", "grade"]].copy()
        log_df["cost"] = log_df["cost"].apply(lambda x: f"${x:,.0f}")
        log_df["dbh"] = log_df["dbh"].apply(lambda x: f'{x}"')
        log_df["health"] = log_df["health"].apply(lambda x: f"{x}%")
        log_df.columns = ["Year", "Action", "Event", "Cost", "DBH", "Health", "Grade"]
        st.dataframe(log_df.reset_index(drop=True), use_container_width=True)

    st.stop()


# ── ACTIVE GAMEPLAY ──
st.title(f"\U0001F333 Year {game['year'] + 1} — Choose Your Action")
st.markdown(f"Managing **{game['num_trees']} {game['species']}** trees in Stand **{game['stand']}**")

# Show last year's event
if game["history"]:
    last = game["history"][-1]
    if last.get("event_msg"):
        if last["event"] in [e["name"] for e in RISK_EVENTS]:
            st.markdown(f'<div class="event-bad"><strong>\u26A0\uFE0F {last["event"]}:</strong> {last["event_msg"]}</div>', unsafe_allow_html=True)
        else:
            st.markdown(f'<div class="event-good"><strong>\u2728 {last["event"]}:</strong> {last["event_msg"]}</div>', unsafe_allow_html=True)

# Metrics bar
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("DBH", f"{game['dbh']}\"", delta=f"+{game['history'][-1]['dbh'] - game['history'][-2]['dbh']:.2f}\"" if len(game['history']) >= 2 else None)
m2.metric("Height", f"{game['height']} ft")
m3.metric("Health", f"{game['health']}%",
          delta=f"{game['health'] - game['history'][-2]['health']}%" if len(game['history']) >= 2 else None)
m4.metric("Grade", game["grade"])
m5.metric("Net Score", f"${calculate_score(game):,.0f}")

st.divider()

# Action selection
st.subheader("Choose an Action")

cols = st.columns(4)
for i, (action_name, action_info) in enumerate(ACTIONS.items()):
    col = cols[i % 4]
    with col:
        cost_display = action_info["cost"] * (game["num_trees"] / 10.0)
        risk_pct = int(action_info["risk"] * 100)

        growth_label = f"{'+' if action_info['growth_mult'] >= 1 else ''}{int((action_info['growth_mult'] - 1) * 100)}% growth"
        health_label = f"{'+' if action_info['health_delta'] >= 0 else ''}{action_info['health_delta']} health"

        # Color-code the growth/health indicators
        growth_color = "green" if action_info["growth_mult"] >= 1 else "red"
        health_color = "green" if action_info["health_delta"] >= 0 else "red"

        st.markdown(f"""
**{action_name}**

{action_info['desc']}

- Cost: **${cost_display:,.0f}**
- Growth: :{growth_color}[{growth_label}]
- Health: :{health_color}[{health_label}]
- Risk: **{risk_pct}%**
        """)

        if st.button(f"Choose {action_name}", key=f"action_{action_name}", use_container_width=True):
            st.session_state.game = advance_year(game, action_name)

# Growth chart so far
if game["history"]:
    st.divider()
    st.subheader("Growth Progress")

    hist_df = pd.DataFrame(game["history"])

    col_left, col_right = st.columns(2)

    with col_left:
        dbh_chart = alt.Chart(hist_df).mark_area(
            line={"color": "#2e7d32"},
            color=alt.Gradient(gradient="linear", stops=[
                alt.GradientStop(color="#e8f5e9", offset=0),
                alt.GradientStop(color="#2e7d32", offset=1)
            ], x1=1, x2=1, y1=1, y2=0)
        ).encode(
            x=alt.X("year:Q", title="Year"),
            y=alt.Y("dbh:Q", title="DBH (inches)", scale=alt.Scale(zero=False)),
            tooltip=["year", "dbh", "action", "event"]
        ).properties(height=250)
        st.altair_chart(dbh_chart, use_container_width=True)

    with col_right:
        health_chart = alt.Chart(hist_df).mark_bar(
            cornerRadiusTopLeft=3, cornerRadiusTopRight=3
        ).encode(
            x=alt.X("year:O", title="Year"),
            y=alt.Y("health:Q", title="Health %", scale=alt.Scale(domain=[0, 100])),
            color=alt.condition(
                alt.datum.health > 50,
                alt.value("#4caf50"),
                alt.value("#f44336")
            ),
            tooltip=["year", "health", "action"]
        ).properties(height=250)
        st.altair_chart(health_chart, use_container_width=True)

    # Action history table
    with st.expander("Action History"):
        display_df = hist_df[["year", "action", "event", "cost", "dbh", "health"]].copy()
        display_df["cost"] = display_df["cost"].apply(lambda x: f"${x:,.0f}")
        display_df.columns = ["Year", "Action", "Event", "Cost", "DBH", "Health"]
        st.dataframe(display_df.reset_index(drop=True), use_container_width=True)
