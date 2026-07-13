# Mosquitto Broker Security Setup Guide

To ensure that unauthorized clients (hackers) cannot connect to your MQTT broker even if they know the broker's IP address, you must enforce credentials authentication.

Here is how to configure a secure Mosquitto broker setup:

---

## 1. Create a Passwords File
The broker checks a password file to authenticate clients. Create a text file named `mosquitto.passwd` with the allowed client usernames:
* `wvm_device`: Used by ESP32 devices to report status and receive commands.
* `wvm_monitor`: Used by the Python GUI Fleet Monitor.

Run the `mosquitto_passwd` utility (installed with Mosquitto) to generate the file and encrypt the passkey (which is set to `SMPM` in our code):

```bash
# Create the password file and register wvm_device with password "SMPM"
mosquitto_passwd -c /etc/mosquitto/mosquitto.passwd wvm_device
# (It will prompt you to enter the password: type "SMPM")

# Add wvm_monitor with password "SMPM"
mosquitto_passwd /etc/mosquitto/mosquitto.passwd wvm_monitor
# (It will prompt you to enter the password: type "SMPM")
```

---

## 2. Configure Mosquitto Configuration
Modify your `mosquitto.conf` (usually located in `/etc/mosquitto/mosquitto.conf` or C:\Program Files\mosquitto\mosquitto.conf) to disable anonymous connections and specify the passwords file:

```conf
# =================================================================
# Security Settings
# =================================================================

# Disable anonymous access (force client authentication)
allow_anonymous false

# Specify location of the password file
password_file /etc/mosquitto/mosquitto.passwd

# Specify the default listener port
listener 1883
```

---

## 3. Restart Mosquitto Broker
Restart the Mosquitto service to load the new configuration:

### Windows:
Open Command Prompt as Administrator and run:
```cmd
net stop mosquitto
net start mosquitto
```

### Linux (Systemd):
```bash
sudo systemctl restart mosquitto
```

Once restarted, Mosquitto will **reject** any connection attempt from clients that do not authenticate with the correct passkey/password (`SMPM`), preventing unauthorized access to the network.
