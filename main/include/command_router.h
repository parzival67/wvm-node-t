#ifndef COMMAND_ROUTER_H
#define COMMAND_ROUTER_H

#include <stdint.h>
#include <stddef.h>

void command_router_dispatch(const char *payload, size_t len);
void command_router_dispatch_config(const char *payload, size_t len);

#endif // COMMAND_ROUTER_H
