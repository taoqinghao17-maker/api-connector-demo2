from connector_demo.sdk import Source, Table, HttpReader, RequestSpec

CITIES = [{"name": "上海", "latitude": 31.23, "longitude": 121.47},
          {"name": "北京", "latitude": 39.90, "longitude": 116.40}]

class WeatherReader(HttpReader):
    name = "weather_api"
    tables = [
        Table(name="current_weather", schema={"city": "STRING", "latitude": "DOUBLE", "longitude": "DOUBLE",
              "observed_at": "STRING", "temperature_c": "DOUBLE", "humidity_pct": "INTEGER", "weather_code": "INTEGER"},
              primary_key=["city"], sync_mode="full_refresh"),
        Table(name="daily_forecast", schema={"city": "STRING", "forecast_date": "STRING",
              "temperature_max_c": "DOUBLE", "temperature_min_c": "DOUBLE"},
              primary_key=["city", "forecast_date"], sync_mode="full_refresh"),
    ]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url="https://api.open-meteo.com/v1/forecast", params={
            "latitude": ",".join(str(c["latitude"]) for c in CITIES),
            "longitude": ",".join(str(c["longitude"]) for c in CITIES),
            "current": "temperature_2m,relative_humidity_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min", "timezone": "Asia/Shanghai", "forecast_days": 3})

    def parse_response(self, ctx, response, stream_slice):
        forecasts = response.json()
        if not isinstance(forecasts, list) or len(forecasts) != len(CITIES):
            raise ValueError("天气接口返回城市数量异常")
        for city, forecast in zip(CITIES, forecasts):
            current = forecast["current"]
            ctx.emit(table="current_weather", record={"city": city["name"], "latitude": forecast["latitude"],
                "longitude": forecast["longitude"], "observed_at": current["time"] + "+08:00",
                "temperature_c": current["temperature_2m"], "humidity_pct": current["relative_humidity_2m"],
                "weather_code": current["weather_code"]})
            daily = forecast["daily"]
            for i, date in enumerate(daily["time"]):
                ctx.emit(table="daily_forecast", record={"city": city["name"], "forecast_date": date,
                    "temperature_max_c": daily["temperature_2m_max"][i], "temperature_min_c": daily["temperature_2m_min"][i]})

source = Source(name="Open-Meteo 天气 · HttpReader", readers=[WeatherReader()])
