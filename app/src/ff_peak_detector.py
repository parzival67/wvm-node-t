import os
import numpy as np
import scipy.signal as signal
import scipy.fftpack
import matplotlib.pyplot as plt

# ==============================================================================
# USER CONFIGURATION BAND
# Configure your target frequency band for Zoom FFT here
# ==============================================================================
ZOOM_FMIN = 1   # Minimum frequency of the target region (Hz)
ZOOM_FMAX = 10000   # Maximum frequency of the target region (Hz)
ZOOM_FFT_SIZE = 16384  # FFT bin size for Zoom FFT (e.g. 8192, 16384)
# ==============================================================================

CSV_PATH = r"D:\docs\PROJECTS\WVM\firmware\wvm-node-t\app\src\vibration_record_130726_1231.csv"

def load_data(csv_path):
    print(f"Loading data from {csv_path}...")
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Exported CSV file '{csv_path}' not found. Please export time-series data first.")
    
    # Read headers to identify columns
    with open(csv_path, 'r') as f:
        header = f.readline().strip().split(',')
    
    # Expecting time_s as the first column, and signal as the second column
    time_col = header[0]
    signal_col = header[1]
    print(f"Detected columns: Time={time_col}, Signal={signal_col}")
    
    # Load data using numpy for speed and robustness
    data = np.genfromtxt(csv_path, delimiter=',', skip_header=1)
    t = data[:, 0]
    y = data[:, 1]
    
    return t, y, signal_col

def find_peaks(freqs, mags, num_peaks=5, prominence=None):
    # Find peaks in the spectrum
    peak_indices, properties = signal.find_peaks(mags, distance=max(1, len(mags) // 200), prominence=prominence)
    
    if len(peak_indices) == 0:
        return []
    
    # Sort peaks by magnitude descending
    top_indices = peak_indices[np.argsort(mags[peak_indices])[::-1][:num_peaks]]
    
    peaks = []
    for idx in top_indices:
        # Interpolate peak using quadratic fit on neighbor bins for high accuracy
        if 0 < idx < len(mags) - 1:
            y0, y1, y2 = mags[idx - 1], mags[idx], mags[idx + 1]
            denom = 2.0 * y1 - y0 - y2
            if denom != 0:
                delta = 0.5 * (y2 - y0) / denom
                delta = max(-0.5, min(0.5, delta))
                df = freqs[idx] - freqs[idx - 1]
                freq_interp = freqs[idx] + delta * df
                mag_interp = y1 - 0.25 * (y0 - y2) * delta
            else:
                freq_interp, mag_interp = freqs[idx], y1
        else:
            freq_interp, mag_interp = freqs[idx], mags[idx]
        
        peaks.append((freq_interp, mag_interp))
        
    return sorted(peaks, key=lambda x: x[0])

def compute_standard_fft(t, y, fs):
    # Detrend to remove DC
    y_detrended = y - np.mean(y)
    n = len(y)
    
    # Apply Hann window to minimize leakage
    win = np.hanning(n)
    spec = np.fft.rfft(y_detrended * win)
    freqs = np.fft.rfftfreq(n, d=1.0/fs)
    
    win_sum = np.sum(win)
    mags = np.abs(spec) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec) / n
    return freqs, mags

def compute_zoom_fft(block, fs, fmin, fmax, nfft):
    fc = (fmin + fmax) / 2.0
    BW = fmax - fmin
    
    # Calculate decimation factor (statically based on bandwidth)
    D = int(min(fs / (2.0 * BW), 16))
    D = max(1, D)
    
    N_zoom = D * nfft
    print(f"Zoom FFT Setup: D={D}, nfft={nfft}, samples needed={N_zoom} (available={len(block)})")
    
    # Detrend raw block
    block_detrended = block - np.mean(block)
    
    # Pad if block is too short
    if len(block_detrended) < N_zoom:
        print(f"Warning: data block length {len(block_detrended)} is smaller than required N_zoom={N_zoom}. Padding with edge values.")
        block_detrended = np.pad(block_detrended, (N_zoom - len(block_detrended), 0), mode='edge')
    else:
        block_detrended = block_detrended[-N_zoom:]
        
    t = np.arange(N_zoom) / fs
    mixed = block_detrended * np.exp(-1j * 2 * np.pi * fc * t)
    
    if D > 1:
        # Decimate complex components separately
        dec_real = signal.decimate(mixed.real, D, zero_phase=True)
        dec_imag = signal.decimate(mixed.imag, D, zero_phase=True)
        decimated = dec_real + 1j * dec_imag
    else:
        decimated = mixed
        
    if len(decimated) < nfft:
        decimated = np.pad(decimated, (0, nfft - len(decimated)))
    else:
        decimated = decimated[-nfft:]
        
    win = np.hanning(nfft)
    windowed = decimated * win
    
    # 1. Standard FFT for discrete peak detection
    spec = np.fft.fft(windowed)
    freqs = fc + np.fft.fftfreq(nfft, 1.0 / (fs / D))
    spec_shifted = np.fft.fftshift(spec)
    freqs_shifted = np.fft.fftshift(freqs)
    win_sum = np.sum(win)
    mags = np.abs(spec_shifted) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec_shifted) / nfft
    
    # 2. Zero-padded FFT for smooth plot curve (4x padding factor)
    plot_pad_factor = 4
    nfft_plot = nfft * plot_pad_factor
    spec_plot = np.fft.fft(windowed, nfft_plot)
    freqs_plot = fc + np.fft.fftfreq(nfft_plot, 1.0 / (fs / D))
    spec_plot_shifted = np.fft.fftshift(spec_plot)
    freqs_plot_shifted = np.fft.fftshift(freqs_plot)
    mags_plot = np.abs(spec_plot_shifted) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec_plot_shifted) / nfft
    
    return freqs_shifted, mags, freqs_plot_shifted, mags_plot, D

def main():
    try:
        t, y, signal_name = load_data(CSV_PATH)
    except Exception as e:
        print(f"Error: {e}")
        return
    
    # Estimate sampling rate fs
    dt_avg = np.mean(np.diff(t))
    fs = 1.0 / dt_avg
    print(f"Estimated Sampling Rate: {fs:.3f} Hz (dt={dt_avg*1e6:.2f} us)")
    print(f"Total samples: {len(y)} ({t[-1] - t[0]:.2f} seconds of data)")
    
    # 1. Standard FFT
    std_freqs, std_mags = compute_standard_fft(t, y, fs)
    std_peaks = find_peaks(std_freqs, std_mags, num_peaks=5)
    
    print("\n--- Top 5 Peaks from Standard FFT (Full Range) ---")
    for i, (freq, mag) in enumerate(std_peaks, 1):
        print(f"Peak #{i}: {freq:.3f} Hz, Magnitude: {mag:.6f} g")
        
    # 2. Zoom FFT
    zoom_freqs, zoom_mags, zoom_freqs_plot, zoom_mags_plot, D = compute_zoom_fft(y, fs, ZOOM_FMIN, ZOOM_FMAX, ZOOM_FFT_SIZE)
    
    # Filter Zoom FFT results for peak detection
    zoom_mask = (zoom_freqs >= ZOOM_FMIN) & (zoom_freqs <= ZOOM_FMAX)
    zf_band = zoom_freqs[zoom_mask]
    zm_band = zoom_mags[zoom_mask]
    
    # Filter Zoom FFT results for plotting (smooth curve)
    plot_mask = (zoom_freqs_plot >= ZOOM_FMIN) & (zoom_freqs_plot <= ZOOM_FMAX)
    zf_plot_band = zoom_freqs_plot[plot_mask]
    zm_plot_band = zoom_mags_plot[plot_mask]
    
    zoom_peaks = find_peaks(zf_band, zm_band, num_peaks=5)
    
    print(f"\n--- Top 5 Peaks from Zoom FFT ({ZOOM_FMIN} - {ZOOM_FMAX} Hz) ---")
    for i, (freq, mag) in enumerate(zoom_peaks, 1):
        print(f"Peak #{i}: {freq:.3f} Hz, Magnitude: {mag:.6f} g")
        
    # 3. Plotting
    fig, axes = plt.subplots(2, 1, figsize=(10, 8))
    plt.subplots_adjust(hspace=0.45)
    
    # Common minimal styling
    for ax in axes:
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['left'].set_color('#cccccc')
        ax.spines['bottom'].set_color('#cccccc')
        ax.grid(True, linestyle='--', alpha=0.5, color='#dddddd')
        ax.tick_params(colors='#555555', labelsize=9)
        ax.yaxis.label.set_color('#333333')
        ax.xaxis.label.set_color('#333333')
        
    # Plot 1: Standard FFT
    axes[0].plot(std_freqs, std_mags, color='#4A90E2', label="Standard FFT", linewidth=1.2)
    # Set y-limits with extra padding at the top to prevent annotation overlaps
    max_std = np.max(std_mags) if len(std_mags) > 0 else 1.0
    axes[0].set_ylim(-0.05 * max_std, max_std * 1.35)
    
    # Mark the peaks on the plot
    if len(std_peaks) > 0:
        pf_coords = [p[0] for p in std_peaks]
        pm_coords = [p[1] for p in std_peaks]
        axes[0].scatter(pf_coords, pm_coords, color='#D0021B', marker='o', s=25, facecolors='none', label='Top Peaks')
        
        # Annotate ONLY the highest peak to avoid clutter
        highest_idx = np.argmax(pm_coords)
        h_freq, h_mag = pf_coords[highest_idx], pm_coords[highest_idx]
        axes[0].annotate(f"{h_freq:.1f} Hz\n{h_mag:.3f} g", xy=(h_freq, h_mag), xytext=(30, 20),
                         textcoords='offset points', fontsize=9, fontweight='bold', color='#D0021B',
                         arrowprops=dict(arrowstyle="->", color='#D0021B', lw=0.8))
        
    axes[0].set_title("Standard FFT Spectrum (Full Range)", fontsize=11, fontweight='bold', color='#333333', pad=12)
    axes[0].set_xlabel("Frequency (Hz)", fontsize=9.5)
    axes[0].set_ylabel("Magnitude (g)", fontsize=9.5)
    axes[0].set_xlim(0, fs/2)
    axes[0].legend(loc='upper center', frameon=False, fontsize=8.5)
    
    # Create clean textbox for Standard FFT peaks listing
    if std_peaks:
        std_peaks_str = "Top Peaks (Full Range):\n" + "\n".join([f"#{i}: {freq:.1f} Hz ({mag:.4f} g)" for i, (freq, mag) in enumerate(std_peaks, 1)])
        props = dict(boxstyle='round,pad=0.4', facecolor='#fafafa', alpha=0.9, edgecolor='#e5e5e5')
        axes[0].text(0.98, 0.95, std_peaks_str, transform=axes[0].transAxes, fontsize=8.5,
                     verticalalignment='top', horizontalalignment='right', bbox=props, color='#333333')

    # Plot 2: Zoom FFT
    axes[1].plot(zf_plot_band, zm_plot_band, color='#E25C5C', label=f"Zoom FFT (D={D})", linewidth=1.3)
    # Set y-limits with extra padding at the top to prevent title overlaps
    max_zoom = np.max(zm_plot_band) if len(zm_plot_band) > 0 else 1.0
    axes[1].set_ylim(-0.05 * max_zoom, max_zoom * 1.35)
    
    if zoom_peaks:
        zf_coords = [p[0] for p in zoom_peaks]
        zm_coords = [p[1] for p in zoom_peaks]
        axes[1].scatter(zf_coords, zm_coords, color='#333333', marker='o', s=25, facecolors='none', label='Top Peaks')
        
        # Annotate ONLY the highest peak to avoid clutter
        highest_idx = np.argmax(zm_coords)
        h_freq, h_mag = zf_coords[highest_idx], zm_coords[highest_idx]
        axes[1].annotate(f"{h_freq:.3f} Hz\n{h_mag:.5f} g", xy=(h_freq, h_mag), xytext=(35, 20),
                         textcoords='offset points', fontsize=9, fontweight='bold', color='#333333',
                         arrowprops=dict(arrowstyle="->", color='#333333', lw=0.8))
        
    axes[1].set_title(f"Zoom FFT Spectrum (Target: {ZOOM_FMIN} - {ZOOM_FMAX} Hz)", fontsize=11, fontweight='bold', color='#333333', pad=12)
    axes[1].set_xlabel("Frequency (Hz)", fontsize=9.5)
    axes[1].set_ylabel("Magnitude (g)", fontsize=9.5)
    axes[1].set_xlim(ZOOM_FMIN, ZOOM_FMAX)
    axes[1].legend(loc='upper left', frameon=False, fontsize=8.5)
    
    # Create clean textbox for Zoom FFT peaks listing
    if zoom_peaks:
        zoom_peaks_str = f"Zoom Peaks ({ZOOM_FMIN}-{ZOOM_FMAX} Hz):\n" + "\n".join([f"#{i}: {freq:.3f} Hz ({mag:.5f} g)" for i, (freq, mag) in enumerate(zoom_peaks, 1)])
        props = dict(boxstyle='round,pad=0.4', facecolor='#fafafa', alpha=0.9, edgecolor='#e5e5e5')
        axes[1].text(0.98, 0.95, zoom_peaks_str, transform=axes[1].transAxes, fontsize=8.5,
                     verticalalignment='top', horizontalalignment='right', bbox=props, color='#333333')
    
    # Save and show
    output_img = "fft_analysis.png"
    plt.savefig(output_img, dpi=150, bbox_inches='tight')
    print(f"\nPlot saved as '{output_img}' in local directory.")
    plt.show()

if __name__ == "__main__":
    main()
