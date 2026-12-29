---
title: O - Open-Closed Principle
date: '2026-03-18'
updated: '2026-05-22'
category: solid
tags: []
summary: 開放和封閉原則指的是在為元件設計新功能的時候可以遵守的規則，其一是當新功能要加入的時候應該要讓元件保持 Closed 的狀態，也就是避免修改到原本的程式維持封閉性，取而代之的是讓元件能夠支援擴充，透過開放擴充的方式讓新的功能可以被安全的加進…
legacy_id: 64
---

## 開放和封閉
開放和封閉原則指的是在為元件設計新功能的時候可以遵守的規則，其一是當新功能要加入的時候應該要讓元件保持 Closed 的狀態，也就是避免修改到原本的程式維持封閉性，取而代之的是讓元件能夠支援擴充，透過開放擴充的方式讓新的功能可以被安全的加進來，類似於一台遊戲機本體還有各種配件的關係。

## 擴充代替修改
下面是一個簡單的例子，`InsurancePremiumDiscountCalculator` 是計算保險會員折扣的計算機工具，在目前的架構中針對健康保險寫了一個計算折扣的方法，不過這種做法會衍生出擴充性不佳的問題，例如某天如果需要新增一個汽車保險、房屋保險等等的，就必須要回頭對這個 `InsurancePremiumDiscountCalculator` 進行修改、加上 override 的方法，維護起來就會變得很麻煩而且有一定程度的風險。

```java
public class InsurancePremiumDiscountCalculator
{
    public int CalculatePremiumDiscount(HealthInsuranceCustomer customer)
    {
        if (customer.isLoyal())
        {
            return 20;
        }

        return 0;
    }
}

public class HealthInsuranceCustomer
{
    // other info of health insurance customer...
    
    public bool isLoyal()
    {
        return true; // or false
    }
}
```

因此比較好的做法是抽出一個上層的 `Customer` 抽象類別，讓共用的 `isLoyal` 方法能夠被底下的方法進行實作，如此在 `InsurancePremiumDiscountCalculator` 裡面使用 `Customer` 就不需要考慮究竟是哪一種保險的會員，都可以呼叫到一樣的方法進行驗證了。

```java
public class InsurancePremiumDiscountCalculator
{
    public int CalculatePremiumDiscount(Customer customer)
    {
        if (customer.isLoyal())
        {
            return 20;
        }

        return 0;
    }
}

abstract class Customer
{
    public abstract bool isLoyal();
}

public class HealthInsuranceCustomer: Customer
{
    // other info of health insurance customer...
    
    public override bool isLoyal()
    {
        return true; // or false
    }
}

public class VehicleInsuranceCustomer: Customer
{
    // other info of vehicle insurance customer...
    
    public override bool isLoyal()
    {
        return true; // or false
    }
}
```
