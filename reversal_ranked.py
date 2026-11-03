import yfinance as yf
import pandas as pd
import numpy as np

def analyze_accumulation_scoring(ticker_symbol, period="1y"):
    ticker = yf.Ticker(ticker_symbol)
    df = ticker.history(period=period, interval="1d")
    
    if df.empty:
        return "No data found."

    # 1. Base Trend & Boundaries
    df['EMA_9'] = df['Close'].ewm(span=9, adjust=False).mean()
    df['EMA_21'] = df['Close'].ewm(span=21, adjust=False).mean()
    
    # 2. Volume Engine (OBV Direction)
    price_change = df['Close'].diff()
    direction = np.where(price_change > 0, 1, np.where(price_change < 0, -1, 0))
    df['OBV'] = (df['Volume'] * direction).cumsum()
    df['OBV_EMA'] = df['OBV'].ewm(span=10, adjust=False).mean()

    # 3. Capital Inflow Engine (CMF)
    cmf_period = 20
    high_low_range = (df['High'] - df['Low']).replace(0, np.nan)
    df['MF_Multiplier'] = ((df['Close'] - df['Low']) - (df['High'] - df['Close'])) / high_low_range
    df['MF_Volume'] = df['MF_Multiplier'].fillna(0) * df['Volume']
    df['CMF'] = df['MF_Volume'].rolling(window=cmf_period).sum() / df['Volume'].rolling(window=cmf_period).sum()

    # 4. Momentum Engine (Standard 14 RSI)
    delta = df['Close'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / (loss.replace(0, np.nan))
    df['RSI'] = 100 - (100 / (1 + rs))
    df['RSI'] = df['RSI'].fillna(50)

    # ==========================================
    # CORE ACCUMULATION SCORING WEIGHTS
    # ==========================================
    df['Score'] = 0
    
    # Weight 1: CMF is recovering or positive (Institutional buying footprint)
    # Give points if CMF is positive OR if it has been rising over the past 3 days (exhaustion check)
    df['Score'] += np.where((df['CMF'] > 0) | (df['CMF'].diff(3) > 0), 30, 0)
    
    # Weight 2: OBV is confirming accumulation
    df['Score'] += np.where(df['OBV'] >= df['OBV_EMA'], 25, 0)
    
    # Weight 3: RSI Rebound out of deep oversold territory (Sellers losing control)
    df['Score'] += np.where((df['RSI'] > 35) & (df['RSI'] < 60), 25, 0)
    
    # Weight 4: Price Proximity to Support (Prevents buying breakouts that are extended)
    df['Score'] += np.where(df['Close'] <= df['EMA_21'] * 1.03, 20, 0)

    # Define Buy Trigger when total score meets or exceeds 70% of conditions
    df['Accumulation_Buy'] = df['Score'] >= 70

    return df[['Close', 'RSI', 'CMF', 'Score', 'Accumulation_Buy']]

# Execute and isolate the early entries
nelcast_scored = analyze_accumulation_scoring("KRISHANA.NS")
print(nelcast_scored[nelcast_scored['Accumulation_Buy'] == True].tail(20))
