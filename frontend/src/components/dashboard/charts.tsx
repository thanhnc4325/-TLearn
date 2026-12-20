"use client";

import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { CATEGORY_PALETTE, CHART_COLORS, formatShortDate } from "./chart-theme";
import { ChartCard, type ChartCardState } from "./ChartCard";

export interface SeriesDef {
  /** key in each data row */
  key: string;
  label: string;
  color?: string;
}

const axisProps = {
  tick: { fontSize: 11, fill: CHART_COLORS.axis },
  tickLine: false,
  axisLine: { stroke: CHART_COLORS.grid },
} as const;

const tooltipStyle = {
  contentStyle: { borderRadius: 10, border: "1px solid #d9e6de", fontSize: 12, boxShadow: "none" },
  labelStyle: { fontWeight: 600 },
} as const;

function seriesColor(s: SeriesDef, i: number) {
  return s.color ?? CATEGORY_PALETTE[i % CATEGORY_PALETTE.length];
}

interface TimeChartProps extends ChartCardState {
  title: string;
  description?: string;
  data: readonly object[];
  /** row key holding an ISO date */
  xKey?: string;
  series: SeriesDef[];
  className?: string;
  variant?: "line" | "area";
}

/** Area chart (single series) or multi-series line chart over time. */
export function LineChartCard({
  title,
  description,
  data,
  xKey = "date",
  series,
  className,
  variant = "line",
  ...state
}: TimeChartProps) {
  const Chart = variant === "area" ? AreaChart : LineChart;
  return (
    <ChartCard title={title} description={description} className={className} {...state}>
      <ResponsiveContainer width="100%" height="100%">
        <Chart data={data} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
          <CartesianGrid stroke={CHART_COLORS.grid} vertical={false} />
          <XAxis dataKey={xKey} tickFormatter={formatShortDate} minTickGap={24} {...axisProps} />
          <YAxis allowDecimals={false} {...axisProps} />
          <Tooltip {...tooltipStyle} labelFormatter={(v) => formatShortDate(String(v))} />
          {series.length > 1 && <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12, paddingTop: 4 }} />}
          {series.map((s, i) =>
            variant === "area" ? (
              <Area
                key={s.key}
                type="monotone"
                dataKey={s.key}
                name={s.label}
                stroke={seriesColor(s, i)}
                fill={seriesColor(s, i)}
                fillOpacity={0.15}
                strokeWidth={2}
              />
            ) : (
              <Line
                key={s.key}
                type="monotone"
                dataKey={s.key}
                name={s.label}
                stroke={seriesColor(s, i)}
                strokeWidth={2}
                dot={false}
              />
            )
          )}
        </Chart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

interface CategoryChartProps extends ChartCardState {
  title: string;
  description?: string;
  /** one row per category */
  data: { name: string; value: number }[];
  className?: string;
  heightClass?: string;
  /** Horizontal bars: use when category labels are long (they get their own label column). */
  horizontal?: boolean;
}

export function BarChartCard({
  title,
  description,
  data,
  className,
  heightClass,
  horizontal,
  ...state
}: CategoryChartProps) {
  return (
    <ChartCard title={title} description={description} className={className} heightClass={heightClass} {...state}>
      <ResponsiveContainer width="100%" height="100%">
        {horizontal ? (
          <BarChart data={data} layout="vertical" margin={{ top: 4, right: 16, left: 4, bottom: 0 }}>
            <CartesianGrid stroke={CHART_COLORS.grid} horizontal={false} />
            <XAxis type="number" allowDecimals={false} {...axisProps} />
            <YAxis type="category" dataKey="name" width={132} interval={0} {...axisProps} />
            <Tooltip {...tooltipStyle} cursor={{ fill: "#f3f8f5" }} />
            <Bar dataKey="value" name="Số lượng" fill={CHART_COLORS.primary} radius={[0, 6, 6, 0]} maxBarSize={28} />
          </BarChart>
        ) : (
          <BarChart data={data} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
            <CartesianGrid stroke={CHART_COLORS.grid} vertical={false} />
            <XAxis dataKey="name" interval={0} {...axisProps} />
            <YAxis allowDecimals={false} {...axisProps} />
            <Tooltip {...tooltipStyle} cursor={{ fill: "#f3f8f5" }} />
            <Bar dataKey="value" name="Số lượng" fill={CHART_COLORS.primary} radius={[6, 6, 0, 0]} maxBarSize={56} />
          </BarChart>
        )}
      </ResponsiveContainer>
    </ChartCard>
  );
}

export function DonutChartCard({ title, description, data, className, heightClass, ...state }: CategoryChartProps) {
  const total = data.reduce((sum, d) => sum + d.value, 0);
  return (
    <ChartCard title={title} description={description} className={className} heightClass={heightClass} {...state}>
      <ResponsiveContainer width="100%" height="100%">
        <PieChart>
          <Pie
            data={data}
            dataKey="value"
            nameKey="name"
            innerRadius="55%"
            outerRadius="80%"
            paddingAngle={2}
            stroke="none"
          >
            {data.map((_, i) => (
              <Cell key={i} fill={CATEGORY_PALETTE[i % CATEGORY_PALETTE.length]} />
            ))}
          </Pie>
          <Tooltip
            {...tooltipStyle}
            formatter={(v, name) => [`${v} (${total ? Math.round((Number(v) / total) * 100) : 0}%)`, name]}
          />
          <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12 }} />
        </PieChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}
