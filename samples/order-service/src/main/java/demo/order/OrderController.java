package demo.order;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/orders")
public class OrderController {
    private final PartnerClient partnerClient;

    public OrderController(PartnerClient partnerClient) {
        this.partnerClient = partnerClient;
    }

    @GetMapping("/{id}")
    public String detail(String id) {
        return "order-" + id;
    }

    @PostMapping
    public String create() {
        partnerClient.notifyCreated();
        return "created";
    }
}
