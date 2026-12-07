# -*- mode: ruby -*-
#
# This file is part of Splunk Platform Automator
#
###############################################################################
# Copyright 2022 Splunk Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
###############################################################################

# Specify minimum Vagrant version and Vagrant API version
Vagrant.require_version '>= 2.2.7'
VAGRANTFILE_API_VERSION = '2'

require 'yaml'
spa_home = File.dirname(File.expand_path(__FILE__))
if ENV['SPA_ENV_DIR'].to_s.empty?
  print "ERROR: SPA_ENV_DIR is not set. Run spa from an env dir (spa init), not from the framework tree.\n"
  exit 2
end
env_dir = File.expand_path(ENV['SPA_ENV_DIR'])
defaults_dir = File.join(spa_home, "defaults")
if ENV['SPLUNK_CONFIG_FILE'].to_s.empty?
  config_dir = File.join(env_dir, "config")
  config_file = File.join(config_dir, "splunk_config.yml")
else
  config_file = File.expand_path(ENV['SPLUNK_CONFIG_FILE'])
  config_dir = File.dirname(config_file)
end
inventory_dir = File.join(env_dir, "inventory")
hosts_file = File.join(inventory_dir, "hosts")
host_vars_dir = File.join(inventory_dir, "host_vars")
defaults = {}

# Check for Ansible binary
system("type ansible > /dev/null 2>&1")
if $?.exitstatus != 0
  print "ERROR: Cannot find ansible binary\n"
  exit 2
end

# Create some dirs if needed
[config_dir, inventory_dir].each do |dir|
  if !File.directory?(dir)
    FileUtils.mkdir_p(dir)
  end
end
# Create empty file, if not there
if !File.file?(hosts_file)
  File.open(hosts_file, "w") do |f|
    f.write("")
  end
end

if !File.file?(config_file)
  print "ERROR: Please copy a config file from the examples dir to #{config_file} to continue\n"
  exit 2
end

# Read YAML file with instance information (box, CPU, RAM, IP addresses)
# Edit the config file to change VM and environment configuration details
settings = YAML.load_file(config_file)

# Create splunk_apps variables
splunk_apps = YAML.load_file(File.join(defaults_dir,"splunk_apps.yml"))
defaults['splunk_apps'] = splunk_apps['splunk_apps']
splunk_apps = defaults['splunk_apps'].dup
if !settings['splunk_apps'].nil?
  splunk_apps = splunk_apps.merge(settings['splunk_apps'])
end

# Check for virtualization provider (VirtualBox only; AWS is terraform.aws via spa)
if !settings.has_key?("virtualbox")
    print "ERROR: No virtualbox section in #{config_file}\n"
    exit 2
end

stanza_merge_list = ['os']
provider = "virtualbox"
virtualbox = YAML.load_file(File.join(defaults_dir, "virtualbox.yml"))
defaults['virtualbox'] = virtualbox['virtualbox']
stanza_merge_list.append(provider)
if !Vagrant.has_plugin?("vagrant-vbguest")
  print "ERROR: Plugin for virtualbox provider is missing, install with 'vagrant plugin install vagrant-vbguest'.\n"
  exit 2
end
# Create inventory/host_vars directory
if !File.directory?(host_vars_dir)
  FileUtils.mkdir_p(host_vars_dir)
end

# Create ansible inventory from the config file
special_host_vars = {}
network = {}
defaults['os'] = {}

# If dynamic IPs are used, calculate the start number
if provider == "virtualbox"
  if !settings['virtualbox'].nil? and !settings['virtualbox']['start_ip'].nil?
    start_ip = settings['virtualbox']['start_ip']
  else
    start_ip = virtualbox['virtualbox']['start_ip']
  end
  ip_array = start_ip.split(".")
  base_ip = ip_array[0..2].join(".")
  start_num = ip_array[3].to_i
end

# Create inventory host vars and groups
host_vars = {}
splunk_host_list = []
settings['splunk_hosts'].each do |splunk_host|
  next if splunk_host.key?('external')
  hostnames = []
  if !splunk_host['name'].nil?
    hostnames.append(splunk_host['name'])
  elsif !splunk_host['list'].nil?
    hostnames = splunk_host['list']
  elsif !splunk_host['iter'].nil?
    iteration = splunk_host['iter']['numbers']
    nums = iteration.split('..')
    startnum = nums[0]
    endnum = nums[1]
    width = endnum.length
    (startnum..endnum).each do |hostnum|
      hostname = hostnum.to_s.rjust(width,'0')
      if !splunk_host['iter']['prefix'].nil?
        hostname = splunk_host['iter']['prefix'] + hostname
      end
      if !splunk_host['iter']['postfix'].nil?
        hostname = hostname + splunk_host['iter']['postfix']
      end
      hostnames.append(hostname)
    end
  end
  hostnames.each do |hostname|
    var_obj = defaults.dup
    stanza_merge_list.each do |config_group|
      if !settings[config_group].nil?
        var_obj[config_group] = var_obj[config_group].merge(settings[config_group])
      end
      if !splunk_host[config_group].nil?
        var_obj[config_group] = var_obj[config_group].merge(splunk_host[config_group])
      end
    end
    special_host_vars[hostname] = var_obj.dup

    per_host_vars = {}
    ['ip_addr', 'site', 'cname'].each do |var|
      if splunk_host[var]
        var_obj = {}
        var_obj[var] = splunk_host[var]
        per_host_vars=per_host_vars.merge(var_obj)
      end

      if !start_ip.nil?
        # Keep the ip, if defined
        if provider == "virtualbox"
          if splunk_host['ip_addr'].nil?
            per_host_vars['ip_addr'] = base_ip+"."+start_num.to_s
          else
            if !splunk_host['list'].nil? or !splunk_host['iter'].nil?
              print "ERROR: 'ip_addr' not allowed when using 'list' or 'iter'!\n"
              exit 2
            end
          end
        end
      end
    end
    host_vars[hostname] = per_host_vars
    if start_num
      start_num += 1
    end
    hosts_entry = {}
    hosts_entry['name'] = hostname
    if provider == "virtualbox"
      hosts_entry['ip_addr'] = per_host_vars['ip_addr']
    end
    if !per_host_vars['ip_addr'].nil?
      network[hostname] = { 'ip_addr' => per_host_vars['ip_addr'] }
    else
      network[hostname] = { 'ip_addr' => "undef" }
    end
    splunk_host_list.push(hosts_entry)

  end
end

# Create-time root disk grow and extra VDI attach: VirtualBox Boot action hook.
# Import has cloned the box disk and the VM UUID exists; power-on has not started.
SPA_SPECIAL_HOST_VARS = special_host_vars
SPA_ENV_DIR = env_dir
unless defined?(SpaVboxRootDisk)
  module SpaVboxRootDisk
    IDE_TYPES = ["PIIX4", "PIIX3", "ICH6"].freeze

    def self.vbox_path(path)
      return path if path.nil? || path.empty?
      if ENV['VAGRANT_WSL_ENABLE_WINDOWS_ACCESS'] == '1'
        Vagrant::Util::Platform.wsl_to_windows_path(path)
      else
        path
      end
    end

    def self.vdi_filename(hostname, n)
      "#{hostname}-dataDisk#{n}.vdi"
    end

    def self.vdi_path(hostname, n)
      File.join(SPA_ENV_DIR, vdi_filename(hostname, n))
    end

    def self.orphan_message(path)
      "spa: extra disk file already exists at #{path} but the VM is not created. Delete that file and redeploy; do not attach the leftover disk."
    end

    def self.root_hdd(info)
      info.each do |key, value|
        next unless key =~ /^(.+)-ImageUUID-(\d+)-(\d+)$/
        controller, port, device = $1, $2, $3
        loc = info["#{controller}-#{port}-#{device}"]
        next if loc.nil? || loc == "none" || loc == "emptydrive"
        next if loc.to_s.downcase.end_with?(".iso")
        return {
          controller: controller,
          port: port,
          device: device,
          uuid: value,
          location: loc,
        }
      end
      nil
    end

    def self.controller_meta(info, controller_name)
      info.each do |key, value|
        next unless key =~ /^storagecontrollername(\d+)$/
        next unless value == controller_name
        n = $1
        return {
          name: controller_name,
          type: info["storagecontrollertype#{n}"],
          portcount: info["storagecontrollerportcount#{n}"].to_i,
          maxportcount: info["storagecontrollermaxportcount#{n}"].to_i,
        }
      end
      nil
    end

    def self.devices_per_port(controller_type)
      return 2 if IDE_TYPES.include?(controller_type.to_s)
      1
    end

    def self.occupied_slots(info, controller)
      slots = []
      info.each do |key, _value|
        next unless key =~ /^(.+)-ImageUUID-(\d+)-(\d+)$/
        next unless $1 == controller
        loc = info["#{controller}-#{$2}-#{$3}"]
        next if loc.nil? || loc == "none"
        slots << [$2.to_i, $3.to_i]
      end
      slots
    end

    def self.next_free_slot(info, controller_name)
      meta = controller_meta(info, controller_name)
      raise "spa: no storage controller metadata for #{controller_name}" if meta.nil?
      occupied = occupied_slots(info, controller_name)
      dpp = devices_per_port(meta[:type])
      max_port = meta[:maxportcount]
      max_port = 1 if max_port <= 0
      (0...max_port).each do |port|
        (0...dpp).each do |device|
          return { port: port, device: device, meta: meta } unless occupied.include?([port, device])
        end
      end
      raise "spa: no free port on controller #{controller_name} to attach extra disk"
    end

    def self.ensure_portcount(driver, vm_uuid, meta, port)
      return if port < meta[:portcount]
      new_count = port + 1
      max_count = meta[:maxportcount]
      new_count = max_count if max_count > 0 && new_count > max_count
      driver.execute("storagectl", vm_uuid, "--name", meta[:name], "--portcount", new_count.to_s)
      meta[:portcount] = new_count
    end

    def self.convert_root_to_vdi(driver, vm_uuid, disk, medium, ui)
      location = medium["Location"]
      raise "spa: root disk has no Location; cannot convert to VDI" if location.nil? || location.empty?
      vdi_path = location.sub(/\.[^.\\\/]+$/i, ".vdi")
      vdi_path = vbox_path(vdi_path)
      ui.info("spa: converting root disk #{medium["Storage format"]} to VDI so it can grow")
      begin
        driver.execute("clonemedium", "disk", disk[:uuid], vdi_path, "--format", "VDI")
      rescue Vagrant::Errors::VBoxManageError
        vdi_path = vdi_path.sub(/\.vdi$/i, "-spa.vdi")
        vdi_path = vbox_path(vdi_path)
        driver.execute("clonemedium", "disk", disk[:uuid], vdi_path, "--format", "VDI")
      end
      new_info = driver.show_medium_info("disk", vdi_path)
      new_uuid = new_info["UUID"]
      driver.execute(
        "storageattach", vm_uuid,
        "--storagectl", disk[:controller],
        "--port", disk[:port].to_s,
        "--device", disk[:device].to_s,
        "--type", "hdd",
        "--medium", vdi_path
      )
      begin
        driver.execute("closemedium", "disk", disk[:uuid], "--delete")
      rescue Vagrant::Errors::VBoxManageError => err
        ui.warn("spa: could not remove the old root medium: #{err}")
      end
      new_uuid
    end

    def self.grow(env)
      machine = env[:machine]
      return unless machine && machine.provider_name == :virtualbox
      return if env[:spa_vm_already_created]
      hostname = machine.name.to_s
      vars = SPA_SPECIAL_HOST_VARS[hostname]
      return if vars.nil? || vars['virtualbox'].nil?
      root_gb = vars['virtualbox']['root_disk_size']
      return if root_gb.nil?
      root_gb = root_gb.to_i
      return if root_gb <= 0
      driver = machine.provider.driver
      vm_uuid = machine.id
      raise "spa: VM UUID missing; cannot grow root disk for #{hostname}" if vm_uuid.nil?
      ui = env[:ui]
      disk = root_hdd(driver.show_vm_info)
      raise "spa: could not find root HDD UUID for #{hostname}" if disk.nil?
      medium = driver.show_medium_info("disk", disk[:uuid])
      current_mb = medium["Capacity"].to_s.split.first.to_i
      requested_mb = root_gb * 1024
      if requested_mb <= current_mb
        ui.info("spa: root disk #{current_mb} MB already >= requested #{requested_mb} MB; skip resize")
        return
      end
      uuid = disk[:uuid]
      fmt = medium["Storage format"].to_s.upcase
      unless ["VDI", "VHD"].include?(fmt)
        uuid = convert_root_to_vdi(driver, vm_uuid, disk, medium, ui)
      end
      ui.info("spa: resizing root disk from #{current_mb} MB to #{requested_mb} MB")
      driver.execute("modifymedium", "disk", uuid, "--resize", requested_mb.to_s)
    end

    def self.disk_size_gb(spec)
      if spec.respond_to?(:key?)
        (spec['size'] || spec[:size]).to_i
      else
        spec.to_i
      end
    end

    def self.additional_disks(vars)
      disks = vars && vars['virtualbox'] && vars['virtualbox']['additional_disks']
      return [] if disks.nil?
      Array(disks)
    end

    def self.attach_extra(env)
      machine = env[:machine]
      return unless machine && machine.provider_name == :virtualbox
      return if env[:spa_vm_already_created]
      hostname = machine.name.to_s
      vars = SPA_SPECIAL_HOST_VARS[hostname]
      return if vars.nil? || vars['virtualbox'].nil?
      disks = additional_disks(vars)
      return if disks.empty?
      driver = machine.provider.driver
      vm_uuid = machine.id
      raise "spa: VM UUID missing; cannot attach extra disks for #{hostname}" if vm_uuid.nil?
      ui = env[:ui]
      info = driver.show_vm_info
      root = root_hdd(info)
      raise "spa: could not find root HDD controller for #{hostname}" if root.nil?
      controller = root[:controller]
      disks.each_with_index do |spec, i|
        n = i + 1
        size_gb = disk_size_gb(spec)
        raise "spa: additional_disks[#{i}] has no size" if size_gb <= 0
        local_path = vdi_path(hostname, n)
        raise orphan_message(local_path) if File.exist?(local_path)
        vbox_filename = vbox_path(local_path)
        ui.info("spa: creating extra disk #{File.basename(local_path)} (#{size_gb} GB)")
        driver.execute("createmedium", "--filename", vbox_filename, "--variant", "Standard", "--size", (size_gb * 1024).to_s)
        info = driver.show_vm_info
        slot = next_free_slot(info, controller)
        ensure_portcount(driver, vm_uuid, slot[:meta], slot[:port])
        ui.info("spa: attaching #{File.basename(local_path)} to #{controller} port #{slot[:port]} device #{slot[:device]}")
        driver.execute(
          "storageattach", vm_uuid,
          "--storagectl", controller,
          "--port", slot[:port].to_s,
          "--device", slot[:device].to_s,
          "--type", "hdd",
          "--medium", vbox_filename
        )
      end
    end

    class RecordCreated
      def initialize(app, env)
        @app = app
      end

      def call(env)
        machine = env[:machine]
        already = false
        if machine && machine.provider_name == :virtualbox && machine.id
          begin
            already = machine.provider.driver.vm_exists?(machine.id)
          rescue StandardError
            already = true
          end
        end
        env[:spa_vm_already_created] = already
        @app.call(env)
      end
    end

    class GrowRootDisk
      def initialize(app, env)
        @app = app
      end

      def call(env)
        SpaVboxRootDisk.grow(env)
        SpaVboxRootDisk.attach_extra(env)
        @app.call(env)
      end
    end

    class Plugin < Vagrant.plugin("2")
      name "spa_vbox_root_disk"

      action_hook(:spa_vbox_root_disk_mark, :machine_action_up) do |hook|
        hook.prepend(SpaVboxRootDisk::RecordCreated)
      end

      action_hook(:spa_vbox_root_disk_grow, VagrantPlugins::ProviderVirtualBox::Action::Boot) do |hook|
        hook.prepend(SpaVboxRootDisk::GrowRootDisk)
      end
    end
  end
end

# Create and configure the specified systems
Vagrant.configure(VAGRANTFILE_API_VERSION) do |config|

  # Loop through YAML file and set per-VM information
  splunk_host_list.each do |server|
    config.vm.define server['name'] do |srv|
      # Setting hostname
      srv.vm.hostname = server['name']

      if provider == "virtualbox"
        # Box image to use
        srv.vm.box = special_host_vars[server['name']]['virtualbox']['box']
        # Define synced folders
        if !special_host_vars[server['name']]['virtualbox']['synced_folder'].nil? and special_host_vars[server['name']]['virtualbox']['synced_folder'].length > 0
          if config.vbguest.no_install == true
            print "ERROR: 'install_vbox_additions' must be set to 'true' to enable synced folders!\n"
            exit 2
          end
          special_host_vars[server['name']]['virtualbox']['synced_folder'].each do |folder|
            srv.vm.synced_folder "#{folder['source']}", "#{folder['target']}"
          end
        end

      end

      # Don't check for box updates
      #srv.vm.box_check_update = false

      # Splunk need some time to shutdown
      srv.vm.boot_timeout = 600
      srv.vm.graceful_halt_timeout = 600

      # Install vbguest additions
      if Vagrant.has_plugin?("vagrant-vbguest")
        config.vbguest.no_install = true
      end
      if provider == "virtualbox" and special_host_vars[server['name']]['virtualbox']['install_vbox_additions'] == true
        if !Vagrant.has_plugin?("vagrant-vbguest")
          print "ERROR: Plugin vagrant-vbguest missing, install with 'vagrant plugin install vagrant-vbguest'.\n"
          exit 2
        end
        config.vbguest.no_install = false

# Will enable this later again, but needs a propre check
#        # Use Caching for package deployments
#        if Vagrant.has_plugin?("vagrant-cachier")
#          config.cache.scope = :box
#        end
      end

      # Disable default shared folder
      srv.vm.synced_folder '.', '/vagrant', disabled: true

      if provider == "virtualbox"
        srv.vm.network :private_network, ip: server['ip_addr']
      end

      # Set per-server VirtualBox provider configuration/overrides
      if provider == "virtualbox"
        srv.vm.provider :virtualbox do |vb, override|
          #override.vm.box = server['box']['vb']
          vb.memory = special_host_vars[server['name']]['virtualbox']['memory']
          vb.cpus = special_host_vars[server['name']]['virtualbox']['cpus']

          if ENV.key?('VAGRANT_WSL_ENABLE_WINDOWS_ACCESS') and ENV['VAGRANT_WSL_ENABLE_WINDOWS_ACCESS'] == '1'
            vb.customize ['modifyvm', :id, '--uartmode1', 'disconnected']
          end
        end
      end

      # Create host_vars dir for this host with ssh infos
      if provider == "virtualbox"
        srv.trigger.after :up do |trigger|
          trigger.info = "Update local Ansible inventory"
          trigger.ruby do |env,machine|
            network_info = {}
            network_info['ip_addr'] = network[machine.name.to_s]['ip_addr']
            network_info['ansible_host'] = network[machine.name.to_s]['ip_addr']
            network_info['ansible_port'] = 22
            network_info['ansible_user'] = machine.ssh_info[:username]
            if machine.communicate.ready?
              # Check for Windows guest
              if (machine.communicate.test("test -d $Env:SystemRoot"))
                network_info['ansible_port'] = 5985
                network_info['ansible_password'] = "vagrant"
                network_info['ansible_connection'] = "winrm"
              else
                network_info['ansible_ssh_private_key_file'] = machine.ssh_info[:private_key_path].first
              end
            end
            if File.file?(hosts_file)
              hosts = File.readlines(hosts_file, chomp: true)
            else
              hosts = []
            end
            hosts.append(machine.name.to_s)
            File.open(hosts_file, "w") do |f|
              f.write(hosts.join("\n"))
            end
            FileUtils.mkdir_p(File.join(host_vars_dir, machine.name.to_s))
            File.open(File.join(host_vars_dir, machine.name.to_s,"network_info.yml"), "w") do |f|
              f.write(network_info.to_yaml)
            end
          end
        end
      end

      # Remove host_vars dir for this host
      destroy_trigger = []
      srv.trigger.after :destroy do |trigger|
        if File.directory?(File.join(host_vars_dir, server['name']))
          # Remove host_vars dir for this host
          destroy_trigger.push(File.join(host_vars_dir, server['name']))
        end
        save_dir = splunk_apps['splunk_save_baseconfig_apps_dir'] || 'saved_base_config_apps'
        save_dir = save_dir.start_with?('/') ? save_dir : File.join(env_dir, save_dir)
        if File.directory?(File.join(save_dir, server['name']))
          # Remove pulled-back baseconfig apps for this host
          destroy_trigger.push(File.join(save_dir, server['name']))
        end
        if destroy_trigger.length > 0
          trigger.info = "Update local Ansible inventory"
          trigger.ruby do |env,machine|
            FileUtils.rm_rf(destroy_trigger.join(' '))
            hosts_file = File.join(inventory_dir, "hosts")
            if File.file?(hosts_file)
              hosts = File.readlines(hosts_file, chomp: true)
            else
              hosts = []
            end
            hosts.each do |host_entry|
              if host_entry =~ /^#{machine.name.to_s}/
                hosts -= [host_entry]
              end
            end
            File.open(hosts_file, "w") do |f|
              f.write(hosts.join("\n"))
            end
          end
        end
      end

      # Allow remote commands, for example workaround for missing python in ubuntu/xenial64
      # Use this command to install python: 'which python || sudo apt-get -y install python'
      if special_host_vars[server['name']]['os'].has_key?("remote_command")
        srv.vm.provision "shell", inline: "#{special_host_vars[server['name']]['os']['remote_command']}"
      end

      # First-boot root filesystem expand after a create-time VDI grow.
      # run: "once" does not retry a failed first boot.
      if !special_host_vars[server['name']]['virtualbox']['root_disk_size'].nil?
        srv.vm.provision "spa-grow-root-fs", type: "shell", privileged: true, run: "once", inline: <<-'SCRIPT'
set -u
log() { echo "spa-grow-root: $*"; }

ROOT_SRC=$(findmnt -n -o SOURCE /)
FSTYPE=$(findmnt -n -o FSTYPE /)
# Do not resolve mapper paths to /dev/dm-N: lvs treats that as a VG name.
TYPE=$(lsblk -ndo TYPE "$ROOT_SRC" | awk '{print $1}')
is_lvm=0
if [ "$TYPE" = "lvm" ]; then
  is_lvm=1
fi

if [ "$is_lvm" -eq 1 ]; then
  PART=$(pvs --noheadings -o pv_name | awk '{print $1}' | head -1)
else
  PART="$ROOT_SRC"
fi
if [ -z "$PART" ]; then
  log "could not find the partition to grow"
  exit 1
fi

DISK_NAME=$(lsblk -ndo PKNAME "$PART" | awk '{print $1}')
PART_NAME=$(lsblk -ndo NAME "$PART" | awk '{print $1}')
if [ -z "$DISK_NAME" ]; then
  PARTNUM=""
else
  PARTNUM=${PART_NAME#"$DISK_NAME"}
  PARTNUM=${PARTNUM#p}
fi
DISK_DEV="/dev/${DISK_NAME}"

if ! command -v growpart >/dev/null 2>&1; then
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y cloud-utils-growpart || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y cloud-utils-growpart || true
  elif command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y
    apt-get install -y cloud-guest-utils || true
  fi
fi

if [ -n "$PARTNUM" ]; then
  if command -v growpart >/dev/null 2>&1; then
    growpart "$DISK_DEV" "$PARTNUM" || log "growpart: already grown or no-op"
  elif command -v parted >/dev/null 2>&1; then
    parted -s "$DISK_DEV" resizepart "$PARTNUM" 100% || log "parted: already grown or no-op"
  else
    log "neither growpart nor parted available"
    exit 1
  fi
else
  log "no partition number for $PART; skip partition grow"
fi

if [ "$is_lvm" -eq 1 ]; then
  pvresize "$PART" || true
  lvextend -l +100%FREE "$ROOT_SRC" || true
fi

case "$FSTYPE" in
  xfs)
    xfs_growfs /
    ;;
  ext4|ext3|ext2)
    resize2fs "$ROOT_SRC"
    ;;
  *)
    log "unsupported fstype $FSTYPE"
    exit 1
    ;;
esac

log "df after grow:"
df -h /
SCRIPT
      end

      #print "Special host vars:\n"
      #puts special_host_vars
    end
  end
end