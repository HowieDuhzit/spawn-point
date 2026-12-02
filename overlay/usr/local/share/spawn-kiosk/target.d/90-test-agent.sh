# VM test agent (tests/kiosk-vm). The unit is condition-gated to virtual machines
# and the agent stays inert without a SPAWNTEST marker disk, so enabling it on
# every console is harmless; it lets a freshly built ISO run the VM suite as is.
chmod 0755 /usr/local/lib/spawn-kiosk/test-agent
systemctl enable spawn-test-agent.service
