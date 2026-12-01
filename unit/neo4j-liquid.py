from py2neo import Graph
import pandas as pd
from unit.path import Args


class KGBuilder:

    def __init__(self, uri, user, password):
        self.graph = Graph(uri, auth=(user, password))
        self.clear()

    def clean_val(self, v):
        if v is None:
            return None
        try:
            if pd.isna(v):
                return None
        except (TypeError, ValueError):
            pass
        v = str(v).strip()
        if v in ["", "-", "--", "nan", "NaN"]:
            return None
        return v

    def valid(self, v):
        return self.clean_val(v) is not None

    def split_vals(self, v):
        v = self.clean_val(v)
        if v is None:
            return []
        return [i.strip() for i in str(v).split(";") if i.strip()]

    def clear(self):
        self.graph.run("MATCH (n) DETACH DELETE n")
        print("Neo4j database cleared")

    def build_pairs(self, components, perf_vals, sel_vals):
        pairs = []
        n = len(components)

        if n == 0:
            m = max(len(perf_vals), len(sel_vals))
            for i in range(m):
                p = perf_vals[i] if i < len(perf_vals) else None
                s = sel_vals[i] if i < len(sel_vals) else None
                pairs.append((None, p, s))
            return pairs

        if len(perf_vals) == n and len(sel_vals) == n:
            for i in range(n):
                pairs.append((components[i], perf_vals[i], sel_vals[i]))
        elif n == 1:
            m = max(len(perf_vals), len(sel_vals), 1)
            for i in range(m):
                p = perf_vals[i] if i < len(perf_vals) else None
                s = sel_vals[i] if i < len(sel_vals) else None
                if p is None and s is None and i > 0:
                    continue
                pairs.append((components[0], p, s))
        elif len(perf_vals) <= 1 and len(sel_vals) <= 1:
            p = perf_vals[0] if perf_vals else None
            s = sel_vals[0] if sel_vals else None
            for c in components:
                pairs.append((c, p, s))
        else:
            m = max(len(perf_vals), len(sel_vals))
            for i in range(max(n, m)):
                c = components[i] if i < n else None
                p = perf_vals[i] if i < len(perf_vals) else None
                s = sel_vals[i] if i < len(sel_vals) else None
                pairs.append((c, p, s))
        return pairs

    def insert_row(self, row, idx):
        raw_components = self.split_vals(row.get("Separation_Component"))
        non_water = [c for c in raw_components if c.lower() != "water"]
        if raw_components and not non_water:
            return  
        components = non_water

        materials = []
        seen = set()
        for mat in self.split_vals(row.get("Membrane_Materials")) + self.split_vals(row.get("Fillers")):
            if mat not in seen:
                seen.add(mat)
                materials.append(mat)

        if not materials:
            return

        tech = self.clean_val(row.get("Separation_Technology"))

        temp = self.clean_val(row.get("Temperature"))
        press = self.clean_val(row.get("Pressure"))
        ph = self.clean_val(row.get("pH"))
        conc = self.clean_val(row.get("Concentration"))
        has_operation = any([temp, press, ph, conc])

        transport_metric = self.clean_val(row.get("Transport metric")) or ""
        perf_vals = self.split_vals(row.get("Transport performance"))

        sel_vals = self.split_vals(row.get("Selectivity"))
        sel_metric = self.clean_val(row.get("Selectivity metric")) or ""

        pairs = self.build_pairs(components, perf_vals, sel_vals)

        op_key = None
        if has_operation:
            op_key = f"{temp}|{press}|{ph}|{conc}"
            self.graph.run("""
                MERGE (o:Operation {key:$key})
                SET o.temperature=$temp,
                    o.pressure=$press,
                    o.ph=$ph,
                    o.concentration=$conc
            """, key=op_key, temp=temp, press=press, ph=ph, conc=conc)

        if tech:
            self.graph.run("MERGE (t:Technology {name:$name})", name=tech)

        for comp, perf, sel in pairs:
            if comp:
                self.graph.run("MERGE (c:Component {name:$name})", name=comp)

            # Transport performance
            if perf is not None:
                self.graph.run("MERGE (p:Transport_performance {value:$val, metric:$metric})",
                               val=perf, metric=transport_metric)
                if has_operation:
                    self.graph.run("""
                        MATCH (o:Operation {key:$key})
                        MATCH (p:Transport_performance {value:$val, metric:$metric})
                        MERGE (o)-[:HAS_Transport_performance]->(p)
                    """, key=op_key, val=perf, metric=transport_metric)
                if comp:
                    self.graph.run("""
                        MATCH (c:Component {name:$comp})
                        MATCH (p:Transport_performance {value:$val, metric:$metric})
                        MERGE (p)-[:FOR_COMPONENT]->(c)
                    """, comp=comp, val=perf, metric=transport_metric)

            # Selectivity
            if sel is not None:
                self.graph.run("MERGE (s:Selectivity {value:$val, metric:$metric})",
                               val=sel, metric=sel_metric)
                if has_operation:
                    self.graph.run("""
                        MATCH (o:Operation {key:$key})
                        MATCH (s:Selectivity {value:$val, metric:$metric})
                        MERGE (o)-[:HAS_SELECTIVITY]->(s)
                    """, key=op_key, val=sel, metric=sel_metric)
                if comp:
                    self.graph.run("""
                        MATCH (c:Component {name:$comp})
                        MATCH (s:Selectivity {value:$val, metric:$metric})
                        MERGE (s)-[:FOR_COMPONENT]->(c)
                    """, comp=comp, val=sel, metric=sel_metric)

        for mat in materials:
            self.graph.run("MERGE (m:Material {name:$name})", name=mat)

            if tech:
                self.graph.run("""
                    MATCH (m:Material {name:$mat})
                    MATCH (t:Technology {name:$tech})
                    MERGE (m)-[:USES_TECHNOLOGY]->(t)
                """, mat=mat, tech=tech)

            for comp in components:
                self.graph.run("""
                    MATCH (m:Material {name:$mat})
                    MATCH (c:Component {name:$comp})
                    MERGE (m)-[:SEPARATES]->(c)
                """, mat=mat, comp=comp)

            if has_operation:
                self.graph.run("""
                    MATCH (m:Material {name:$mat})
                    MATCH (o:Operation {key:$key})
                    MERGE (m)-[:OPERATED_UNDER]->(o)
                """, mat=mat, key=op_key)
            else:
                for perf in perf_vals:
                    self.graph.run("""
                        MATCH (m:Material {name:$mat})
                        MATCH (p:Transport_performance {value:$val, metric:$metric})
                        MERGE (m)-[:HAS_Transport_performance]->(p)
                    """, mat=mat, val=perf, metric=transport_metric)

                for sel in sel_vals:
                    self.graph.run("""
                        MATCH (m:Material {name:$mat})
                        MATCH (s:Selectivity {value:$val, metric:$metric})
                        MERGE (m)-[:HAS_SELECTIVITY]->(s)
                    """, mat=mat, val=sel, metric=sel_metric)

    def insert_all(self, df):
        for i, row in df.iterrows():
            self.insert_row(row, i)
        print("Knowledge graph construction completed")


if __name__ == "__main__":
    liquid_path = Args().liquid
    URI = "bolt://localhost:7687"
    USER = "your_name"
    PASSWORD = "your_password"

    df = pd.read_excel(liquid_path)

    kg = KGBuilder(URI, USER, PASSWORD)
    kg.insert_all(df)
