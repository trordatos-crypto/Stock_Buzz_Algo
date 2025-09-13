import os
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time
import yaml
import pandas as pd
from logger import logger

class OITrackerStrategy:
    def __init__(self, broker, config):
        self.broker = broker
        self.config = config
        self.symbol_initials = self.config['symbol_initials']
        self.index_symbol = self.config['index_symbol']
        self.strike_count = self.config['strike_count']
        self.update_interval = self.config['update_interval']

        self.broker.download_instruments()
        self.instruments = self.broker.instruments_df[self.broker.instruments_df['tradingsymbol'].str.startswith(self.symbol_initials)]
        if self.instruments.shape[0] == 0:
            logger.error(f"No instruments found for {self.symbol_initials}")
            raise Exception(f"No instruments found for {self.symbol_initials}")

        # Get the instrument for the index symbol from the config
        self.nifty_instrument = self.broker.instruments_df[self.broker.instruments_df['tradingsymbol'] == self.index_symbol.split(':')[1]]
        if self.nifty_instrument.shape[0] == 0:
            logger.error(f"{self.index_symbol} instrument not found")
            raise Exception(f"{self.index_symbol} instrument not found")
        self.nifty_token = self.nifty_instrument.iloc[0]['instrument_token']


        self.call_options = []
        self.put_options = []
        self.strikes = []

        self.call_df = pd.DataFrame()
        self.put_df = pd.DataFrame()
        self.nifty_df = pd.DataFrame()

        self._initialize_instruments()


        logger.info("OI Tracker strategy initialized")

    def _get_strike_difference(self):
        ce_instruments = self.instruments[self.instruments['instrument_type'] == 'CE']
        if ce_instruments.shape[0] < 2:
            logger.error(f"Not enough CE instruments found for {self.symbol_initials} to calculate strike difference")
            return 50 # Default to 50

        ce_instruments_sorted = ce_instruments.sort_values('strike')
        return abs(ce_instruments_sorted.iloc[1]['strike'] - ce_instruments_sorted.iloc[0]['strike'])

    def _initialize_instruments(self):
        logger.info("Initializing instruments...")

        # Get current Nifty price
        quote = self.broker.get_quote(self.index_symbol)
        nifty_price = quote[self.index_symbol]['last_price']

        # Determine ATM strike
        strike_diff = self._get_strike_difference()
        atm_strike = round(nifty_price / strike_diff) * strike_diff

        # Determine strikes to track
        self.strikes = [atm_strike + (i * strike_diff) for i in range(-self.strike_count, self.strike_count + 1)]

        # Find option instruments
        for strike in self.strikes:
            call_instrument = self.instruments[(self.instruments['strike'] == strike) & (self.instruments['instrument_type'] == 'CE')]
            put_instrument = self.instruments[(self.instruments['strike'] == strike) & (self.instruments['instrument_type'] == 'PE')]

            if not call_instrument.empty:
                self.call_options.append(call_instrument.iloc[0].to_dict())
            if not put_instrument.empty:
                self.put_options.append(put_instrument.iloc[0].to_dict())

        logger.info(f"Tracking strikes: {self.strikes}")
        logger.info(f"Found {len(self.call_options)} call options and {len(self.put_options)} put options.")


    def run(self):
        logger.info("OI Tracker strategy started")
        while True:
            self.update_data()
            self._display_tables()
            time.sleep(self.update_interval)

    def _display_tables(self):
        os.system('clear' if os.name == 'posix' else 'cls')
        from tabulate import tabulate

        styled_call_df, call_alerts = self._apply_styles(self.call_df.copy())
        styled_put_df, put_alerts = self._apply_styles(self.put_df.copy())

        print("==== Call Options ====")
        print(tabulate(styled_call_df, headers='keys', tablefmt='psql'))
        print("\n==== Put Options ====")
        print(tabulate(styled_put_df, headers='keys', tablefmt='psql'))
        print("\n==== Nifty ====")
        print(tabulate(self.nifty_df, headers='keys', tablefmt='psql'))

        # Alert if more than 30% of cells are colored
        if call_alerts > (self.call_df.shape[0] * 6 * 0.3): # 6 columns with changes
            print('\a') # ASCII bell character for audible alert
            print("\n\033[91m**** ALERT: More than 30% of cells in the CALL table are color-coded! ****\033[0m")

        if put_alerts > (self.put_df.shape[0] * 6 * 0.3):
            print('\a')
            print("\n\033[91m**** ALERT: More than 30% of cells in the PUT table are color-coded! ****\033[0m")

    def _apply_styles(self, df):
        if df.empty:
            return df, 0

        alert_count = 0
        styled_df = df.copy()

        # Define thresholds as per user request
        thresholds = {
            '3min': lambda p: p > 10 or p > 15, # > 10% or > 15% in 3 mins
            '5min': lambda p: p < 12,           # < 12% in 5 mins
            '10min': lambda p: p > 15,          # > 15% in 10 mins (corrected from 3 mins)
            '15min': lambda p: p > 30,          # > 30% in 15 mins
            '30min': lambda p: p > 30,          # > 30% in 30 mins
            '3hr': lambda p: p > 100,         # > 100% in 3 hours
        }

        for col_name, rule in thresholds.items():
            if col_name in styled_df.columns:
                def apply_color(val):
                    nonlocal alert_count
                    if isinstance(val, str) and '%' in val:
                        try:
                            percentage_change = float(val.split('%')[0])
                            if rule(percentage_change):
                                alert_count += 1
                                return f"\033[91m{val}\033[0m"  # Red color
                        except (ValueError, IndexError):
                            pass
                    return val
                styled_df[col_name] = styled_df[col_name].apply(apply_color)

        return styled_df, alert_count


    def update_data(self):
        logger.info("Updating data...")
        from datetime import datetime, timedelta

        to_date = datetime.now()
        # NOTE: Fetching 3 hours of data every minute is inefficient.
        # A better approach for a long-running process would be to fetch the data once
        # at the start and then only fetch the latest minute's data on subsequent updates.
        from_date_3hr = to_date - timedelta(hours=3)

        # Update Nifty data
        nifty_data = self.broker.historical_data(self.nifty_token, from_date_3hr, to_date, "minute")
        self._update_nifty_df(nifty_data)

        # Update options data
        self._update_options_df('CE', self.call_options, from_date_3hr, to_date)
        self._update_options_df('PE', self.put_options, from_date_3hr, to_date)

    def _update_nifty_df(self, nifty_data):
        if not nifty_data:
            return

        df = pd.DataFrame(nifty_data)
        df['date'] = pd.to_datetime(df['date'])
        df = df.set_index('date')

        current_price = df['close'].iloc[-1]

        time_deltas = {'3min': 3, '5min': 5, '10min': 10, '15min': 15, '30min': 30, '3hr': 180}

        changes = {'Strike': 'NIFTY', 'Current': current_price}

        for name, delta in time_deltas.items():
            past_time = df.index[-1] - timedelta(minutes=delta)
            past_price = df.loc[df.index.asof(past_time)]['close']

            price_change = current_price - past_price
            percentage_change = (price_change / past_price) * 100

            changes[name] = f"{percentage_change:.2f}% ({price_change:.2f})"

        self.nifty_df = pd.DataFrame([changes])


    def _update_options_df(self, option_type, options, from_date, to_date):

        all_changes = []

        for option in options:
            instrument_token = option['instrument_token']
            strike = option['strike']

            historical_data = self.broker.historical_data(instrument_token, from_date, to_date, "minute", oi=True)

            if not historical_data:
                continue

            df = pd.DataFrame(historical_data)
            df['date'] = pd.to_datetime(df['date'])
            df = df.set_index('date')

            current_oi = df['oi'].iloc[-1]

            changes = {'Strike': strike, 'Current OI': current_oi}

            time_deltas = {'3min': 3, '5min': 5, '10min': 10, '15min': 15, '30min': 30, '3hr': 180}

            for name, delta in time_deltas.items():
                past_time = df.index[-1] - timedelta(minutes=delta)
                past_oi_series = df.loc[df.index.asof(past_time)]

                if not past_oi_series.empty:
                    past_oi = past_oi_series['oi']
                    oi_change = current_oi - past_oi
                    percentage_change = (oi_change / past_oi) * 100 if past_oi != 0 else 0
                    changes[name] = f"{percentage_change:.2f}% ({oi_change})"
                else:
                    changes[name] = "N/A"

            all_changes.append(changes)

        if option_type == 'CE':
            self.call_df = pd.DataFrame(all_changes)
        else:
            self.put_df = pd.DataFrame(all_changes)


if __name__ == '__main__':
    from brokers.zerodha import ZerodhaBroker

    config_file = os.path.join(os.path.dirname(__file__), "configs/oi_tracker.yml")
    with open(config_file, 'r') as f:
        config = yaml.safe_load(f)['default']

    if os.getenv("BROKER_TOTP_ENABLE") == "true":
        broker = ZerodhaBroker(without_totp=False)
    else:
        broker = ZerodhaBroker(without_totp=True)

    strategy = OITrackerStrategy(broker, config)
    strategy.run()
